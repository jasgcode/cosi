import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import (
    GroupedEvidence,
    Journal,
    JournalError,
    Supervisor,
    read_journal,
)
from cosi.supervisor.replay import replay
from cosi_experiments import durable

SPACE = JointSpace("arm.v1", "joint_position", "arm", ("x",), ((-1, 1),), 10)
TARGET = JointTarget(SPACE, (0.25,), 5)
CELL = Cell(
    ResourceMap("trial", (Interface(SPACE.interface, "arm", "control"),), {}),
    {"arm": Owned("A", 7)},
)


def grouped(path: Path) -> Journal:
    return Journal(
        path,
        build="grouped",
        clock_domain="scripted",
        policy=GroupedEvidence(max_delay_ns=10),
    )


def approved(journal: Journal, clock: Callable[[], int] = lambda: 10) -> Supervisor:
    driver = Supervisor(
        CELL,
        SPACE,
        ExecutionLimits(10, 100),
        journal=journal,
        first_command_id=42,
        clock=clock,
    )
    assert driver.client("A").submit("first", TARGET, expires_ns=60).command_id == 42
    return driver


def receive(driver: Supervisor) -> None:
    assert driver.dispatch(42).message is not None
    assert driver.observe(dict(id=42, event="received", at_ns=10)) == "received"


def outcomes(path: Path) -> list[str]:
    return [row["outcome"] for row in read_journal(path).events]


def test_matching_receipt_waits_with_dispatch(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        receive(driver)
        assert outcomes(path) == ["approved"]
        assert journal.flush_deadline_ns == 20


def test_approval_is_immediate(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        approved(journal)
        assert read_journal(path).status("A", "first").command_id == 42
        assert journal.flush_deadline_ns is None


def test_dispatch_is_pending(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        assert driver.dispatch(42).message
        assert outcomes(path) == ["approved"]
        assert journal.flush_deadline_ns == 20


def test_next_approval_groups_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        receive(driver)
        commit = journal._commit
        snapshots = []

        def inspect_commit() -> None:
            commit()
            snapshots.append(outcomes(path))

        monkeypatch.setattr(journal, "_commit", inspect_commit)
        driver.client("A").submit("second", TARGET, expires_ns=60)
        assert snapshots == [["approved", "dispatched", "received", "approved"]]
        assert journal.flush_deadline_ns is None


@pytest.mark.parametrize(
    ("now", "reason"), [(60, "expired"), (56, "insufficient_time")]
)
def test_suppression_can_wait(tmp_path: Path, now: int, reason: str) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        t = 10
        driver = approved(journal, lambda: t)
        t = now
        assert driver.dispatch(42).outcome == reason
        assert outcomes(path) == ["approved"]
        driver.client("A").submit("second", TARGET, expires_ns=100)
        assert outcomes(path) == ["approved", reason, "approved"]


def test_third_row_forces_commit(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        receive(driver)
        driver.observe(dict(id=42, event="received", at_ns=10))
        assert outcomes(path) == ["approved", "dispatched", "received", "received"]
        assert journal.flush_deadline_ns is None


def test_idle_deadline_uses_first_event(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        now = 10
        driver = approved(journal, lambda: now)
        driver.dispatch(42)
        now = 19
        driver.observe(dict(id=42, event="received", at_ns=now))
        journal.flush_if_due(now)
        assert outcomes(path) == ["approved"]
        journal.flush_if_due(20)
        assert outcomes(path) == ["approved", "dispatched", "received"]
        assert journal.flush_deadline_ns is None


def test_explicit_flush(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        receive(approved(journal))
        journal.flush()
        assert outcomes(path) == ["approved", "dispatched", "received"]


def test_clean_close(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        receive(approved(journal))
    assert read_journal(path).closed
    assert outcomes(path) == ["approved", "dispatched", "received"]


def interrupt(path: Path, stage: str) -> None:
    def stop() -> None:
        os._exit(42)

    with grouped(path) as journal:
        driver = approved(journal)
        receive(driver)
        if stage == "pending":
            stop()
        journal._commit = stop
        driver.client("A").submit("second", TARGET, expires_ns=60)


@pytest.mark.parametrize("stage", ["pending", "during_commit"])
def test_interrupted_group(tmp_path: Path, stage: str) -> None:
    path = tmp_path / "trial.sqlite"
    process = subprocess.run(
        [sys.executable, __file__, str(path), stage], timeout=10, check=False
    )
    assert process.returncode == 42
    history = read_journal(path)
    assert not history.closed
    assert replay(history).checked == 1
    assert history.status("A", "first").dispatch == "unknown"
    assert history.status("A", "first").execution == "unknown"
    assert history.status("A", "second").outcome == "unknown_request"


@pytest.mark.parametrize("lost_ack", [False, True], ids=["rollback", "lost_ack"])
def test_uncertain_group_blocks_release(
    tmp_path: Path, lost_ack: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        receive(driver)
        commit = journal._commit

        def fail() -> None:
            if lost_ack:
                commit()
            raise sqlite3.OperationalError("commit result lost")

        monkeypatch.setattr(journal, "_commit", fail)
        with pytest.raises(JournalError):
            driver.client("A").submit("second", TARGET, expires_ns=60)
        with pytest.raises(JournalError):
            driver.dispatch(43)
        with pytest.raises(JournalError):
            driver.client("B").request_control("grant")
        assert driver.revoke("A", successor="B") == "revoked"
        assert driver.retirement_request()["generation"] == 8
    assert replay(read_journal(path)).checked == (4 if lost_ack else 1)


def test_revoke_commits_evidence_in_order(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        receive(driver)
        assert driver.revoke("A", successor="B") == "revoked"
        assert outcomes(path) == ["approved", "dispatched", "received", "revoked"]
        assert driver.client("B").request_control("grant").outcome == "refused"


def test_replay_keeps_terminal_evidence(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        receive(driver)
        driver.observe(dict(id=42, event="completed", at_ns=10))
        history = read_journal(path)
        assert history.status("A", "first").execution == "completed"
        assert replay(history).checked == 4


@pytest.mark.parametrize(("scheduled", "pending"), [(20, True), (21, False)])
def test_idle_flush_yields_to_ready_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scheduled: int, pending: bool
) -> None:
    now = 10

    def advance(deadline: int) -> None:
        nonlocal now
        now = max(now, deadline)

    monkeypatch.setattr(durable, "monotonic_ns", lambda: now)
    monkeypatch.setattr(durable, "wait_until", advance)
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal, lambda: now)
        receive(driver)
        durable.wait_for_cycle(scheduled, journal)
        assert (journal.flush_deadline_ns is not None) is pending
        assert driver.revoke("A", successor="B") == "revoked"
        assert outcomes(path) == ["approved", "dispatched", "received", "revoked"]


def test_strict_receipt_stays_immediate(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with Journal(path, build="strict", clock_domain="scripted") as journal:
        receive(approved(journal))
        assert outcomes(path) == ["approved", "dispatched", "received"]


def test_late_receipt_cannot_attach_to_another_dispatch(tmp_path: Path) -> None:
    path = tmp_path / "trial.sqlite"
    with grouped(path) as journal:
        driver = approved(journal)
        driver.client("A").submit("second", TARGET, expires_ns=60)
        assert driver.dispatch(42).message
        assert driver.dispatch(43).message
        assert driver.observe(dict(id=42, event="received", at_ns=10)) == "received"
        assert journal.flush_deadline_ns is None
        assert replay(read_journal(path)).checked == 5


if __name__ == "__main__":
    interrupt(Path(sys.argv[1]), sys.argv[2])
