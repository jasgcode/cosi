import json
import select
import socket
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic, monotonic_ns, sleep

import pytest

from cosi.execution.client import Message
from cosi.execution.protocol import heartbeat, open_session
from cosi.execution.simulation import Process, child, exchange
from cosi.kernel.authorization import ExecutionLimits
from cosi_experiments.shared import MS, SPACE

RETIRE = dict(op="retire", session="load", resource="arm", generation=8)
CANCEL = dict(op="cancel", session="load", resource="arm", generation=7, id=42)


@dataclass
class Peer:
    worker: Process
    sock: socket.socket
    reader: socket.SocketIO
    serial: int = 0

    def send(self, msg: Message) -> str:
        return exchange(self.worker, msg)["event"]

    def pulse(self, sequence: int) -> None:
        assert (
            self.send(heartbeat("load", "arm", 7, sequence, monotonic_ns()))
            == "heartbeat"
        )

    def submit(
        self, key: int, *, hold: int = 5, ttl: int = 500, generation: int = 7
    ) -> str:
        now = monotonic_ns()
        cmd = dict(
            session="load",
            resource="arm",
            generation=generation,
            owner="A",
            id=key,
            space=SPACE.id,
            positions_rad=[0, 0, 0],
            issued_ns=now,
            not_before_ns=now,
            expires_ns=now + ttl * MS,
            hold_ns=hold * MS,
        )
        return self.send(dict(op="receive", command=cmd))

    def inspect(self) -> Message:
        return exchange(self.worker, dict(op="inspect"))

    def wait(self, check: Callable[[Message], bool]) -> Message:
        deadline = monotonic() + 1
        while not check(log := self.inspect()):
            assert monotonic() < deadline, log
            sleep(0.001)
        return log

    def event(self, name: str, key: int = 42) -> Message:
        return self.wait(
            lambda log: any(
                row["event"] == name and row.get("id") == key for row in log["events"]
            )
        )

    def request(self, op: str, key: int = 42) -> Message:
        msg = json.loads(self.reader.readline())
        self.serial += 1
        assert msg["exchange_id"] == self.serial
        assert msg["op"] == op
        if op == "start":
            assert msg["command"]["id"] == key
        if op in ("poll", "cancel"):
            assert msg["id"] == key
        return msg

    def reply(self, event: str, **fields: object) -> None:
        frame = {"exchange_id": self.serial, "event": event, **fields}
        self.sock.sendall(json.dumps(frame).encode() + b"\n")

    def dispatch(self, key: int = 42, *, hold: int = 5) -> None:
        assert self.submit(key, hold=hold) == "received"
        self.request("start", key)

    def poll(self, key: int = 42) -> int:
        self.dispatch(key)
        start = monotonic_ns()
        self.reply("started", id=key, at_ns=start)
        self.request("poll", key)
        return start + 5 * MS

    def finish(self, end: int, key: int = 42) -> Message:
        self.reply("completed", id=key, at_ns=end)
        return self.event("completed", key)

    def next_command(self, key: int = 43) -> None:
        self.request("start", key)
        start = monotonic_ns()
        self.reply("started", id=key, at_ns=start)
        self.request("poll", key)
        self.finish(start + 5 * MS, key)

    def assert_blocked(self, op: str) -> None:
        assert self.inspect()["transport"]["in_flight"] == op
        assert not select.select([self.sock], [], [], 0)[0]

    def expired(self) -> Message:
        log = self.wait(lambda log: log["watchdog"]["trip"] is not None)
        trip = log["watchdog"]["trip"]
        assert trip["event"] == "watchdog_expired"
        assert trip["at_ns"] >= log["watchdog"]["deadline_ns"]
        return trip

    def uncertain(self, key: int = 42) -> None:
        self.event("controller_unknown", key)
        assert self.submit(44) == "controller_unknown"
        assert self.send(RETIRE) == "controller_unknown"

    def retire(self) -> None:
        assert self.send(RETIRE) == "retiring"
        assert self.request("retire")["generation"] == 8

    def acknowledge_retirement(self) -> None:
        self.reply(
            "retired",
            session="load",
            resource="arm",
            generation=8,
            at_ns=monotonic_ns(),
        )
        self.wait(lambda log: log["transport"]["in_flight"] is None)

    def stop(self) -> None:
        self.request("cancel")
        self.reply("cancelling", id=42)
        self.request("poll")
        self.reply("preempted", id=42, at_ns=monotonic_ns())
        self.event("preempted")


@pytest.fixture(params=["python", "rust"])
def engine(request: pytest.FixtureRequest, binary: Path) -> Path | None:
    return binary if request.param == "rust" else None


@contextmanager
def peer(
    engine: Path | None,
    path: Path,
    *,
    watchdog: int = 0,
    budget: int = 500,
    preempt: bool = True,
) -> Generator[Peer]:
    args = [str(engine)] if engine else [sys.executable, "-m", "cosi.execution"]
    session = open_session(
        "load",
        7,
        replace(SPACE, max_hold_ns=120 * MS),
        ExecutionLimits(120 * MS, 500 * MS),
        preempt_latency_ns=MS if preempt else 0,
        watchdog_timeout_ns=watchdog * MS,
    )
    addr = str(path / "a.sock")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(addr)
        listener.listen()
        listener.settimeout(1)
        args.extend(
            [
                "--realtime",
                "--controller",
                addr,
                "--persistent",
                "--async-ipc",
                "--exchange-us",
                str(budget * 1000),
            ]
        )
        with child(args) as worker:
            assert worker.stdin and worker.stdout
            worker.stdin.write(json.dumps(session).encode() + b"\n")
            worker.stdin.flush()
            ready = select.select([worker.stdout, listener], [], [], 2)[0]
            assert listener in ready, "executor did not initiate controller session"
            sock, _ = listener.accept()
            with sock, sock.makefile("rb", buffering=0) as reader:
                sock.settimeout(2)
                rig = Peer(worker, sock, reader)
                rig.request("bind")
                rig.reply("bound", independent_timeout=True)
                assert select.select([worker.stdout], [], [], 2)[0]
                assert json.loads(worker.stdout.readline()) == {"event": "opened"}
                if watchdog:
                    rig.pulse(1)
                yield rig
                assert not select.select([listener], [], [], 0)[0]


def test_delayed_start_ack(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        rig.dispatch()
        assert rig.submit(43) == "received"
        rig.assert_blocked("start")
        assert rig.inspect()["starts"] == []
        start = monotonic_ns()
        rig.reply("started", id=42, at_ns=start)
        rig.request("poll")
        rig.finish(start + 5 * MS)
        rig.next_command()
        assert [c["id"] for c in rig.inspect()["starts"]] == [42, 43]


def test_heartbeat_during_slow_poll(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, watchdog=100) as rig:
        end = rig.poll()
        first = rig.inspect()["watchdog"]["deadline_ns"]
        sleep(0.04)
        rig.pulse(2)
        sleep(0.04)
        rig.pulse(3)
        sleep(max(0, (first + MS - monotonic_ns()) / 1e9))
        rig.assert_blocked("poll")
        assert rig.finish(end)["watchdog"]["trip"] is None


def test_watchdog_expires_during_slow_poll(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, watchdog=60) as rig:
        end = rig.poll()
        assert rig.submit(43) == "received"
        assert rig.expired()["discarded_id"] == 43
        rig.assert_blocked("poll")
        rig.finish(end)
        assert rig.send(RETIRE) == "watchdog_expired"


def test_frozen_controller(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, watchdog=60, budget=180) as rig:
        rig.dispatch()
        rig.pulse(2)
        rig.expired()
        rig.assert_blocked("start")
        rig.uncertain()


def test_pending_expires_during_ipc(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        end = rig.poll()
        assert rig.submit(43, ttl=30) == "received"
        rig.event("expired", 43)
        rig.assert_blocked("poll")
        rig.finish(end)
        assert rig.submit(44) == "received"
        rig.next_command(44)


def test_cancel_before_start(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        end = rig.poll()
        assert rig.submit(43) == "received"
        assert rig.send(dict(CANCEL, id=43)) == "cancelled_before_start"
        rig.finish(end)
        assert rig.submit(44) == "received"
        rig.next_command(44)


def test_cancel_while_dispatching(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        rig.dispatch(hold=100)
        assert rig.send(CANCEL) == "cancelling"
        assert rig.submit(43) == "received"
        rig.assert_blocked("start")
        rig.reply("started", id=42, at_ns=monotonic_ns())
        rig.stop()
        rig.next_command()


def test_cancel_while_polling(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        end = rig.poll()
        assert rig.send(CANCEL) == "cancelling"
        assert rig.submit(43) == "received"
        rig.assert_blocked("poll")
        rig.finish(end)
        rig.next_command()


def test_watchdog_during_dispatch(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, watchdog=50) as rig:
        rig.dispatch(hold=100)
        started = monotonic_ns()
        assert rig.submit(43) == "received"
        assert rig.expired()["discarded_id"] == 43
        rig.assert_blocked("start")
        rig.reply("started", id=42, at_ns=started)
        rig.stop()
        assert rig.send(RETIRE) == "watchdog_expired"


def test_duplicate_stops(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        rig.dispatch(hold=100)
        rig.reply("started", id=42, at_ns=monotonic_ns())
        rig.event("started")
        assert rig.send(CANCEL) == "cancelling"
        rig.request("cancel")
        assert rig.send(CANCEL) == "cancelling"
        rig.assert_blocked("cancel")
        rig.reply("cancelling", id=42)
        rig.request("poll")
        rig.reply("preempted", id=42, at_ns=monotonic_ns())
        rig.event("preempted")


def test_retire_during_dispatch(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        rig.dispatch(hold=100)
        assert rig.send(RETIRE) == "draining"
        assert rig.submit(43, generation=8) != "received"
        rig.assert_blocked("start")
        rig.reply("started", id=42, at_ns=monotonic_ns())
        rig.stop()
        rig.retire()
        rig.acknowledge_retirement()
        assert rig.send(RETIRE) == "retired"


def test_retire_ack_delayed(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        rig.retire()
        assert rig.send(RETIRE) == "retiring"
        assert rig.submit(43, generation=8) != "received"
        rig.assert_blocked("retire")
        rig.acknowledge_retirement()
        assert rig.send(RETIRE) == "retired"
        assert rig.submit(43, generation=8) == "received"
        rig.next_command()


def test_watchdog_expires_during_retirement(
    engine: Path | None, tmp_path: Path
) -> None:
    with peer(engine, tmp_path, watchdog=60) as rig:
        rig.retire()
        rig.expired()
        rig.assert_blocked("retire")
        rig.acknowledge_retirement()
        assert rig.send(RETIRE) == "watchdog_expired"
        assert rig.submit(43, generation=8) == "watchdog_expired"


def test_stale_response(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        end = rig.poll()
        previous = rig.serial
        rig.finish(end)
        rig.poll(43)
        rig.reply("completed", id=42, at_ns=end, exchange_id=previous)
        rig.uncertain(43)
        assert [
            r["id"] for r in rig.inspect()["events"] if r["event"] == "completed"
        ] == [42]


def test_terminal_vs_cancellation(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        rig.dispatch(hold=100)
        start = monotonic_ns()
        rig.reply("started", id=42, at_ns=start)
        rig.event("started")
        assert rig.send(CANCEL) == "cancelling"
        rig.request("cancel")
        end = start + 100 * MS
        sleep(max(0, (end - monotonic_ns()) / 1e9))
        rig.reply("already_terminal", id=42)
        rig.request("poll")
        log = rig.finish(end)
        assert [r["event"] for r in log["events"]] == ["started", "completed"]


def test_exchange_timeout(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, budget=50) as rig:
        rig.dispatch()
        rig.uncertain()
        assert rig.reader.read(1) == b""


def test_worker_termination_on_peer_loss(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        rig.poll()
        assert rig.submit(43) == "received"
        rig.sock.shutdown(socket.SHUT_WR)
        rig.uncertain()
        assert rig.reader.read(1) == b""


def test_saturated_pending_slot(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as rig:
        end = rig.poll()
        assert rig.submit(43) == "received"
        assert rig.submit(44) == "busy"
        rig.assert_blocked("poll")
        rig.finish(end)
        rig.next_command()


def test_supervisor_disconnect_during_ipc(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, watchdog=400) as rig:
        end = rig.poll()
        assert rig.submit(43) == "received"
        assert rig.worker.stdin and rig.worker.stdout
        rig.worker.stdin.close()
        sleep(0.03)
        before = monotonic_ns()
        rig.reply("completed", id=42, at_ns=end)
        assert rig.worker.wait(timeout=2) == 0
        result = json.loads(rig.worker.stdout.readline())
        assert result["trip"]["event"] == "disconnected"
        assert result["trip"]["discarded_id"] == 43
        assert result["trip"]["at_ns"] < before
        assert result["terminal"]["event"] == "completed"


def test_bounded_shutdown(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, budget=80) as rig:
        rig.poll()
        assert rig.submit(43) == "received"
        assert rig.worker.stdin
        rig.worker.stdin.close()
        assert rig.worker.wait(timeout=1) == 0
        assert rig.reader.read(1) == b""


def test_nonpreemptible_dispatch_is_not_evidence_of_start(
    engine: Path | None, tmp_path: Path
) -> None:
    with peer(engine, tmp_path, preempt=False) as rig:
        rig.dispatch()
        assert rig.send(CANCEL) == "dispatching"
        assert rig.inspect()["starts"] == []
        rig.assert_blocked("start")
        rig.reply("expired", id=42, at_ns=monotonic_ns())
        assert rig.event("expired")["starts"] == []


def test_start_after_watchdog_deadline_is_invalid_evidence(
    engine: Path | None, tmp_path: Path
) -> None:
    with peer(engine, tmp_path, watchdog=60) as rig:
        rig.dispatch(hold=100)
        deadline = rig.inspect()["watchdog"]["deadline_ns"]
        rig.expired()
        rig.reply("started", id=42, at_ns=deadline)
        rig.uncertain()
        assert rig.inspect()["starts"] == []


def test_watchdog_can_expire_between_retirement_ack_and_retry(
    engine: Path | None, tmp_path: Path
) -> None:
    with peer(engine, tmp_path, watchdog=100) as rig:
        rig.retire()
        rig.acknowledge_retirement()
        assert rig.inspect()["watchdog"]["trip"] is None
        rig.expired()
        assert rig.send(RETIRE) == "watchdog_expired"
        assert rig.submit(43, generation=8) == "watchdog_expired"
