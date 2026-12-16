import json
import os
import select
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from time import monotonic_ns

import pytest

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import open_session
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned, Transferring
from cosi.supervisor import (
    Journal,
    JournalError,
    JournalWriter,
    Supervisor,
    read_journal,
)
from cosi.supervisor.records import Event
from cosi.supervisor.replay import replay

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CASES = json.loads((FIXTURES / "journal.json").read_text())["cases"]
SPACE = JointSpace(**json.loads((FIXTURES / "actions.json").read_text())["space"])
MS = 1_000_000
LIMITS = ExecutionLimits(20 * MS, 100 * MS)
TARGET = JointTarget(SPACE, (0.25, -0.5, 0.75), 20 * MS)
CELL = Cell(
    ResourceMap(
        "trial",
        (
            Interface(SPACE.interface, "arm", "control"),
            Interface("rgb", "camera", "observe"),
        ),
        {"camera": frozenset({"C"})},
    ),
    {"arm": Owned("A", 7)},
)


def session(
    journal: JournalWriter, clock: Callable[[], int] = lambda: 10 * MS
) -> Supervisor:
    return Supervisor(
        CELL, SPACE, LIMITS, first_command_id=42, clock=clock, journal=journal
    )


def test_empty_writer_gets_the_first_request_and_command() -> None:
    class RecordingWriter:
        failed = False

        def __init__(self) -> None:
            self.rows: list[tuple[Event, Message]] = []
            self.flushed = 0

        def __len__(self) -> int:
            return len(self.rows)

        def start(
            self,
            cell: Cell,
            space: JointSpace,
            limits: ExecutionLimits,
            first_command_id: int,
        ) -> None:
            assert (cell, space, limits, first_command_id) == (CELL, SPACE, LIMITS, 42)

        def append(self, event: Event, payload: Message) -> None:
            self.rows.append((event, payload))

        def flush(self) -> None:
            self.flushed = len(self.rows)

    writer = RecordingWriter()
    supervisor = session(writer)
    reply = supervisor.client("A").submit("move", TARGET, expires_ns=100 * MS)
    assert reply.command_id == 42
    event, payload = writer.rows[0]
    assert event.outcome == "approved"
    assert payload["input"]["expires_ns"] == 100 * MS
    release = supervisor.dispatch(42).message
    assert release is not None
    assert writer.flushed == 1
    assert payload["command"] == release["command"]


def child(path: Path, stage: str) -> None:
    def pause(message: Message) -> None:
        print(json.dumps(message), flush=True)
        sys.stdin.readline()
        raise AssertionError("Expected abrupt process termination")

    with Journal(path, build="fixture", clock_domain="scripted") as journal:
        supervisor = session(journal)
        if stage == "uncommitted":
            journal._commit = lambda: pause({})
        supervisor.client("A").submit("move", TARGET, expires_ns=100 * MS)
        if stage == "approved":
            pause({})
        release = supervisor.dispatch(42).message
        assert release is not None
        if stage == "flushed":
            journal.flush()
        pause(release)


def interrupt(path: Path, stage: str, send: Exchange) -> None:
    with subprocess.Popen(
        [sys.executable, __file__, str(path), stage],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as writer:
        try:
            assert writer.stdout and select.select([writer.stdout], [], [], 10)[0]
            message = json.loads(writer.stdout.readline())
            if stage in ("released", "flushed"):
                assert send({**message, "now_ns": 11 * MS})["event"] == "received"
                assert send(dict(op="advance", now_ns=12 * MS))["event"] == "started"
            else:
                assert not message
        finally:
            writer.kill()
            writer.wait(timeout=5)


def fail_write(
    journal: Journal,
    supervisor: Supervisor,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = supervisor.client("A")
    commit = journal._commit
    if fault == "lost_ack":
        assert client.submit("move", TARGET, expires_ns=100 * MS).command_id == 42

    def fail() -> None:
        if fault == "lost_ack":
            commit()
        raise sqlite3.OperationalError("lost commit result")

    monkeypatch.setattr(journal, "_commit", fail)
    with pytest.raises(JournalError):
        client.submit("next", TARGET, expires_ns=100 * MS)
    assert client.status("next").outcome == "unknown_request"
    with pytest.raises(JournalError):
        supervisor.dispatch(42)
    with pytest.raises(JournalError):
        supervisor.client("B").request_control("grant")
    assert supervisor.revoke("A", successor="B") == "revoked"
    assert supervisor.retirement_request()["generation"] == 8


def run_case(
    case: Message, path: Path, send: Exchange, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 10 * MS
    with Journal(path, build="fixture", clock_domain="scripted") as journal:
        supervisor = session(journal, lambda: now)
        if "fault" in case:
            fail_write(journal, supervisor, case["fault"], monkeypatch)
            return
        if not case["events"]:
            return
        actor = case.get("actor", "A")
        if "handoff" in case:
            supervisor.revoke("A", successor="B")
            report = send({**supervisor.retirement_request(), "now_ns": now})
            assert report["event"] == "retired"
            if case["handoff"] == "deliver":
                assert supervisor.observe(report) == "confirmed"
            actor = "B"
            grant = supervisor.client(actor).request_control("grant")
            if case["handoff"] == "drop":
                assert grant.outcome == "refused"
                return
            assert grant.outcome == "granted"
        if "commit_end_ms" in case:
            commit = journal._commit

            def delayed() -> None:
                nonlocal now
                commit()
                now = case["commit_end_ms"] * MS

            monkeypatch.setattr(journal, "_commit", delayed)
        client = supervisor.client(actor)
        first = client.submit("move", TARGET, expires_ns=100 * MS)
        if case["id"] in ("retry", "conflict"):
            expiry = 100 if case["id"] == "retry" else 99
            retry = client.submit("move", TARGET, expires_ns=expiry * MS)
            assert retry.retry == (expiry == 100)
            assert client.status("move") == first
        elif case["id"] in ("revocation_before_release", "equal_timestamps"):
            if case["id"] != "equal_timestamps":
                now += MS
            supervisor.revoke("A", successor="B")
            assert supervisor.dispatch(42).message is None
        elif "commit_end_ms" in case:
            assert supervisor.dispatch(42).message is None
        elif case["starts"]:
            assert first.command_id == 42
            release = supervisor.dispatch(42).message
            assert release is not None
            now = 11 * MS
            supervisor.observe(send({**release, "now_ns": now}))
            now = 12 * MS
            started = send(dict(op="advance", now_ns=now))
            assert started["event"] == "started"
            if case.get("run") != "drop":
                supervisor.observe(started)
                now = 32 * MS
                supervisor.observe(send(dict(op="advance", now_ns=now)))


def journal_backends(case: Message) -> tuple[str, ...]:
    if (
        os.getenv("COSI_FULL_MATRIX") == "1"
        or "handoff" in case
        or "run" in case
        or case.get("crash") in ("released", "flushed")
    ):
        return ("python", "rust")
    return ("python",)


@pytest.mark.parametrize(
    "case,backend",
    [
        pytest.param(case, backend, id=f"{case['id']}-{backend}")
        for case in CASES
        for backend in journal_backends(case)
    ],
)
def test_journal(
    case: Message,
    backend: str,
    binary: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "trial.sqlite"
    with executor(binary if backend == "rust" else None) as send:
        assert send(open_session("trial", 7, SPACE, LIMITS))["event"] == "opened"
        if "crash" in case:
            interrupt(path, case["crash"], send)
        else:
            run_case(case, path, send, monkeypatch)
        if "version" in case:
            with sqlite3.connect(path) as db:
                db.execute(f"PRAGMA user_version={case['version']}")
            db.close()
            with pytest.raises(JournalError, match="version"):
                read_journal(path)
        else:
            history = read_journal(path)
            result = replay(history)
            assert result.checked == len(history.events)
            assert result.closed == history.closed
            assert history.closed == ("crash" not in case and "fault" not in case)
            assert history.config["ownership"]["arm"] == {"owner": "A", "generation": 7}
            assert history.config["readers"] == {"camera": ["C"]}
            assert history.config["build"] == "fixture"
            assert history.config["clock_domain"] == "scripted"
            assert [r["outcome"] for r in history.events] == case["events"]
            assert [r["sequence"] for r in history.events] == list(
                range(1, len(history.events) + 1)
            )
            if case["id"] == "equal_timestamps":
                assert {r["observed_ns"] for r in history.events} == {10 * MS}
            if "approved" in case["events"]:
                actor = "B" if "handoff" in case else "A"
                result = history.status(actor, "move")
                assert result.outcome == "approved" and result.command_id == 42
                assert result.execution == case.get("execution", "unknown")
                record = next(r for r in history.events if r["outcome"] == "approved")
                assert record["input"]["action"]["positions_rad"] == list(
                    TARGET.positions_rad
                )
                assert record["command"]["expires_ns"] == 100 * MS
                assert record["command"]["generation"] == (8 if actor == "B" else 7)
                if "crash" in case:
                    assert result.dispatch == (
                        "dispatched" if case["crash"] == "flushed" else "unknown"
                    )
            if case["id"] == "refusal":
                assert history.status("B", "move").outcome == "refused"
            if case["id"] == "reopen_interrupted":
                assert read_journal(path) == history
                with pytest.raises(FileExistsError):
                    with Journal(path, build="new"):
                        pytest.fail("Resumed old journal")
        assert [c["id"] for c in send(dict(op="inspect"))["starts"]] == case["starts"]


@pytest.mark.parametrize("backend", ["python", "rust"])
@pytest.mark.parametrize("deliver", [True, False])
def test_live_journal_handoff(
    tmp_path: Path, binary: Path, backend: str, deliver: bool
) -> None:
    limits = ExecutionLimits(20 * MS, 1000 * MS)
    path = tmp_path / "live.sqlite"
    with (
        executor(binary if backend == "rust" else None, realtime=True) as send,
        Journal(path, build="live") as journal,
    ):
        assert send(open_session("trial", 7, SPACE, limits))["event"] == "opened"
        supervisor = Supervisor(CELL, SPACE, limits, journal=journal)
        a, b = supervisor.client("A"), supervisor.client("B")
        assert (
            a.submit("old", TARGET, expires_ns=monotonic_ns() + 900 * MS).command_id
            == 1
        )
        assert read_journal(path).status("A", "old").command_id == 1
        delayed = supervisor.dispatch(1).message
        assert delayed is not None
        supervisor.revoke("A", successor="B")
        report = send(supervisor.retirement_request())
        assert report["event"] == "retired"
        if deliver:
            supervisor.observe(report)
        grant = b.request_control("grant")
        assert supervisor.observe(send(delayed)) == "stale_generation"
        if deliver:
            assert grant.outcome == "granted"
            assert (
                b.submit("new", TARGET, expires_ns=monotonic_ns() + 900 * MS).command_id
                == 2
            )
            message = supervisor.dispatch(2).message
            assert message is not None
            assert supervisor.observe(send(message)) == "received"
        else:
            assert grant.outcome == "refused"
        assert [c["id"] for c in send(dict(op="inspect"))["starts"]] == (
            [2] if deliver else []
        )
    history = read_journal(path)
    assert replay(history).checked == len(history.events)
    assert history.status("B", "grant") == grant
    assert history.status("B", "new").execution == "unknown"


def test_busy_sqlite_blocks_grant_and_previously_approved_work(tmp_path: Path) -> None:
    path = tmp_path / "locked.sqlite"
    with Journal(path, build="lock") as journal, closing(sqlite3.connect(path)) as lock:
        supervisor = session(journal)
        supervisor.client("A").submit("move", TARGET, expires_ns=100 * MS)
        supervisor.revoke("A", successor="B")
        supervisor.observe({**supervisor.retirement_request(), "event": "retired"})
        lock.execute("BEGIN IMMEDIATE")
        with pytest.raises(JournalError):
            supervisor.client("B").request_control("grant")
        lock.rollback()
        assert journal.failed
        assert supervisor.cell.ownership["arm"] == Transferring("B", 8, "confirmed")
        with pytest.raises(JournalError):
            supervisor.dispatch(42)
    assert read_journal(path).status("B", "grant").outcome == "unknown_request"


def test_retry_namespace_and_prior_unknown_id(tmp_path: Path) -> None:
    path = tmp_path / "unsigned.sqlite"
    largest = 2**64 - 1
    with Journal(path, build="test") as journal:
        supervisor = Supervisor(
            CELL,
            SPACE,
            LIMITS,
            clock=lambda: largest - 30 * MS,
            first_command_id=largest,
            journal=journal,
        )
        assert supervisor.dispatch(largest).outcome == "unknown_command"
        supervisor.client("B").submit("same", TARGET, expires_ns=largest)
        supervisor.client("A").submit("same", TARGET, expires_ns=largest)
        assert supervisor.dispatch(largest).message is not None
    history = read_journal(path)
    assert history.status("B", "same").outcome == "refused"
    assert history.status("A", "same").command_id == largest
    assert history.status("A", "same").dispatch == "dispatched"


@pytest.mark.parametrize("damage", ["gap", "command", "report", "config"])
def test_reject_invalid_history(tmp_path: Path, damage: str) -> None:
    path = tmp_path / "damaged.sqlite"
    with Journal(path, build="test") as journal:
        supervisor = session(journal)
        supervisor.client("A").submit("move", TARGET, expires_ns=100 * MS)
        supervisor.dispatch(42)
        supervisor.observe(dict(id=42, event="started"))
    with closing(sqlite3.connect(path)) as db:
        if damage == "gap":
            db.execute("DELETE FROM events WHERE sequence=2")
        elif damage == "config":
            db.execute("UPDATE session SET config='{}'")
        else:
            seq = 1 if damage == "command" else 3
            row = json.loads(
                db.execute(
                    "SELECT data FROM events WHERE sequence=?", (seq,)
                ).fetchone()[0]
            )
            row[damage]["id"] = 43
            db.execute(
                "UPDATE events SET data=? WHERE sequence=?", (json.dumps(row), seq)
            )
        db.commit()
    with pytest.raises(JournalError):
        read_journal(path)


if __name__ == "__main__":
    child(Path(sys.argv[1]), sys.argv[2])
