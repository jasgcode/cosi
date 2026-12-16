import json
import socket
import sys
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, monotonic_ns, sleep
from typing import BinaryIO

import pytest

from cosi.execution.client import Message
from cosi.execution.protocol import open_session
from cosi.execution.simulation import Process, child, exchange, freeze, simulation
from cosi.kernel.authorization import ExecutionLimits
from cosi_experiments.shared import MS, SPACE

SESSION = open_session(
    "load", 7, SPACE, ExecutionLimits(20 * MS, 500 * MS), preempt_latency_ns=MS
)
RETIRE = dict(op="retire", session="load", resource="arm", generation=8)
CANCEL = dict(op="cancel", session="load", resource="arm", generation=7, id=42)


def receive(key: int = 42) -> Message:
    t = monotonic_ns()
    return dict(
        op="receive",
        command=dict(
            session="load",
            resource="arm",
            generation=7,
            owner="A",
            id=key,
            space=SPACE.id,
            positions_rad=[0, 0, 0],
            issued_ns=t,
            not_before_ns=t,
            expires_ns=t + 500 * MS,
            hold_ns=15 * MS,
        ),
    )


@pytest.fixture(params=["python", "rust"])
def engine(request: pytest.FixtureRequest, binary: Path) -> Path | None:
    return binary if request.param == "rust" else None


def frame(request: Message, **data: object) -> bytes:
    return json.dumps(dict(exchange_id=request["exchange_id"], **data)).encode() + b"\n"


@contextmanager
def peer(
    engine: Path | None, path: Path, budget: int = 500_000
) -> Generator[tuple[Process, socket.socket, BinaryIO]]:
    args = [str(engine)] if engine else [sys.executable, "-m", "cosi.execution"]
    addr = str(path / "test.sock")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(addr)
        listener.listen()
        listener.settimeout(1)
        with (
            child(
                [
                    *args,
                    "--realtime",
                    "--controller",
                    addr,
                    "--persistent",
                    "--exchange-us",
                    str(budget),
                ]
            ) as worker,
            ThreadPoolExecutor(1) as pool,
        ):
            opening = pool.submit(exchange, worker, SESSION)
            sock, _ = listener.accept()
            with sock, sock.makefile("rb") as reader:
                sock.settimeout(2)
                bind = json.loads(reader.readline())
                assert bind["op"] == "bind"
                sock.sendall(frame(bind, event="bound", independent_timeout=True))
                assert opening.result() == {"event": "opened"}
                yield worker, sock, reader
                listener.setblocking(False)
                with pytest.raises(BlockingIOError):
                    listener.accept()


def test_bind_once(engine: Path | None) -> None:
    with simulation(engine, SESSION, persistent=True) as rig:
        assert rig.opened == {"event": "opened"}
        assert rig.send(SESSION)["event"] == "invalid_message"
        assert rig.send(dict(op="inspect"))["transport"]["connections"] == 1


def test_reuse_across_commands(engine: Path | None) -> None:
    with simulation(engine, SESSION, persistent=True) as rig:
        for key in (42, 43):
            assert rig.send(receive(key))["event"] == "received"
            sleep(0.05)
        log = rig.send(dict(op="inspect"))
        assert [e["event"] for e in log["events"]] == ["started", "completed"] * 2
        assert log["transport"]["connections"] == 1
        assert log["transport"]["exchanges"] >= 5


def test_repeated_poll(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as (worker, sock, reader):
        exchange(worker, receive())
        start = json.loads(reader.readline())
        sock.sendall(frame(start, event="started", id=42, at_ns=monotonic_ns()))
        for _ in range(2):
            poll = json.loads(reader.readline())
            assert poll["op"] == "poll"
            sock.sendall(
                frame(poll, event="running", id=42, due_ns=monotonic_ns() + MS)
            )
        poll = json.loads(reader.readline())
        sock.sendall(frame(poll, event="completed", id=42, at_ns=monotonic_ns()))
        assert (
            exchange(worker, dict(op="inspect"))["events"][-1]["event"] == "completed"
        )


def test_fragmented_reply(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as (worker, sock, reader):
        exchange(worker, receive())
        data = frame(
            json.loads(reader.readline()), event="started", id=42, at_ns=monotonic_ns()
        )
        for part in (data[:1], data[1:-1], data[-1:]):
            sock.sendall(part)
            sleep(0.001)
        assert exchange(worker, dict(op="inspect"))["events"][0]["event"] == "started"
        sock.shutdown(socket.SHUT_RDWR)


def test_buffered_requests(engine: Path | None) -> None:
    with simulation(engine, SESSION, persistent=True) as rig:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(rig.link.path)
            sock.settimeout(2)
            sock.sendall(
                b'{"op":"inspect","exchange_id":7}\n{"op":"inspect","exchange_id":8}\n'
            )
            with sock.makefile("rb") as reader:
                assert [
                    json.loads(reader.readline())["exchange_id"] for _ in range(2)
                ] == [7, 8]


@pytest.mark.parametrize(
    "fault",
    [
        "oversize",
        "malformed",
        "wrong_id",
        "wrong_event",
        "disconnect_before_ack",
        "wrong_exchange",
        "partial_eof",
    ],
)
def test_poisoned_session(engine: Path | None, tmp_path: Path, fault: str) -> None:
    with peer(engine, tmp_path) as (worker, sock, reader):
        exchange(worker, receive())
        req = json.loads(reader.readline())
        valid = frame(req, event="started", id=42, at_ns=monotonic_ns())
        match fault:
            case "oversize":
                sock.sendall(b" " * 65536 + valid)
            case "malformed":
                sock.sendall(b"{\n")
            case "wrong_id":
                sock.sendall(frame(req, event="started", id=41, at_ns=monotonic_ns()))
            case "wrong_event":
                sock.sendall(frame(req, event="completed", id=42, at_ns=monotonic_ns()))
            case "wrong_exchange":
                sock.sendall(
                    frame(
                        {**req, "exchange_id": 1},
                        event="started",
                        id=42,
                        at_ns=monotonic_ns(),
                    )
                )
            case "partial_eof":
                sock.sendall(valid[:-1])
                sock.shutdown(socket.SHUT_WR)
            case _:
                sock.shutdown(socket.SHUT_WR)
        assert (
            exchange(worker, dict(op="inspect"))["events"][-1]["event"]
            == "controller_unknown"
        )
        assert exchange(worker, receive(43))["event"] == "controller_unknown"
        assert exchange(worker, RETIRE)["event"] == "controller_unknown"
        try:
            assert reader.read(1) == b""
        except ConnectionResetError:
            assert fault == "oversize"


def test_disconnect_during_hold(engine: Path | None) -> None:
    with simulation(engine, SESSION, persistent=True) as rig:
        rig.send(receive())
        assert rig.events()[0]["event"] == "started"
        rig.kill_executor()
        sleep(0.05)
        assert rig.observe()["events"][-1]["event"] == "completed"


def test_frozen_controller_timeout(engine: Path | None) -> None:
    with simulation(engine, SESSION, persistent=True, exchange_us=30000) as rig:
        with freeze(rig.controller):
            begin = monotonic()
            rig.send(receive())
            assert rig.events()[-1]["event"] == "controller_unknown"
            assert 0.02 < monotonic() - begin < 0.5
        assert rig.send(RETIRE)["event"] == "controller_unknown"


def test_late_reply_is_never_reused(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path, 30000) as (worker, sock, reader):
        exchange(worker, receive())
        data = frame(
            json.loads(reader.readline()), event="started", id=42, at_ns=monotonic_ns()
        )
        for part in (data[:1], data[1:2]):
            sock.sendall(part)
            sleep(0.02)
        assert reader.read(1) == b""
        assert exchange(worker, receive(43))["event"] == "controller_unknown"


def test_executor_freezes(engine: Path | None) -> None:
    with simulation(engine, SESSION, persistent=True) as rig:
        rig.send(receive())
        rig.events()
        with freeze(rig.executor):
            sleep(0.06)
            before = monotonic_ns()
            assert rig.observe()["events"][-1]["at_ns"] < before
        assert rig.events()[-1]["event"] == "completed"


def test_disconnect_at_retirement(engine: Path | None, tmp_path: Path) -> None:
    with (
        peer(engine, tmp_path) as (worker, sock, reader),
        ThreadPoolExecutor(1) as pool,
    ):
        report = pool.submit(exchange, worker, RETIRE)
        assert json.loads(reader.readline())["op"] == "retire"
        sock.shutdown(socket.SHUT_WR)
        assert report.result()["event"] == "controller_unknown"
        assert exchange(worker, RETIRE)["event"] == "controller_unknown"


def test_shutdown_closes_stream(engine: Path | None, tmp_path: Path) -> None:
    with peer(engine, tmp_path) as (worker, _, reader):
        assert worker.stdin
        worker.stdin.close()
        assert reader.read(1) == b""
        assert worker.wait(timeout=2) == 0


@pytest.mark.parametrize("fault", ["premature", "disconnect", "unsolicited_stop"])
def test_uncertain_end(engine: Path | None, tmp_path: Path, fault: str) -> None:
    with peer(engine, tmp_path) as (worker, sock, reader):
        exchange(worker, receive())
        start = json.loads(reader.readline())
        at = monotonic_ns()
        sock.sendall(frame(start, event="started", id=42, at_ns=at))
        poll = json.loads(reader.readline())
        assert poll["op"] == "poll"
        if fault == "disconnect":
            sock.shutdown(socket.SHUT_WR)
        else:
            event = "completed" if fault == "premature" else "preempted"
            sock.sendall(frame(poll, event=event, id=42, at_ns=at + MS))
        assert (
            exchange(worker, dict(op="inspect"))["events"][-1]["event"]
            == "controller_unknown"
        )
        assert exchange(worker, RETIRE)["event"] == "controller_unknown"
        assert exchange(worker, receive(43))["event"] == "controller_unknown"


def test_second_stream_cannot_start(engine: Path | None) -> None:
    with simulation(engine, SESSION, persistent=True) as rig:
        with pytest.raises(ConnectionError):
            rig.device(dict(op="start", command=receive()["command"]))
        assert rig.send(receive())["event"] == "received"
        assert rig.events()[0]["event"] == "started"
