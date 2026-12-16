import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import monotonic_ns

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.execution.client import Message, executor
from cosi.execution.protocol import encode, heartbeat, open_session
from cosi.execution.streaming import InferenceWorker, ObservationBuffer
from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import AuthorizedCommand, ExecutionLimits, dispatch_check
from cosi.kernel.observations import (
    Frame,
    Job,
    Proposal,
    Requirements,
    Snapshot,
    authorize_proposal,
    prepare,
)
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi_experiments.shared import MS, SPACE

CASES = json.loads(
    (Path(__file__).parents[1] / "fixtures/observations.json").read_text()
)
MAP = ResourceMap(
    "trial",
    (
        Interface(SPACE.interface, "arm", "control"),
        Interface("camera", "camera", "observe"),
        Interface("joint", "joint", "observe"),
    ),
    {"camera": frozenset(["A", "C"]), "joint": frozenset(["A"])},
)
CELL = Cell(MAP, {"arm": Owned("A", 7)})
REQ = Requirements(("camera",), 30 * MS, 10 * MS)
LIMITS = ExecutionLimits(5 * MS, 8 * MS)
ACTION = JointTarget(SPACE, (0.2, 0, 0), MS)


def frame(seq: int, t: int) -> Frame:
    return Frame("camera", seq, t * MS, t * MS, 0.2)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_selection(case: Message) -> None:
    buffer = ObservationBuffer(MAP, capacity=3)

    def publish(data: list[object]) -> str:
        source, seq, captured, received, position = data
        assert (
            isinstance(source, str)
            and isinstance(seq, int)
            and isinstance(captured, int)
            and isinstance(received, int)
            and isinstance(position, int)
        )
        return buffer.publish(
            Frame(source, seq, captured * MS, received * MS, position)
        )

    for row in case["frames"]:
        status = publish(row)
        if status != "accepted":
            assert status == case["expected"]
            if status in ("duplicate", "out_of_order"):
                value = buffer.select("A", REQ, 100 * MS)
                assert isinstance(value, Snapshot)
                assert value.frames[0].sequence == case["frames"][0][1]
            return
    req = Requirements(
        tuple(case.get("sources", ["camera"])),
        30 * MS,
        10 * MS,
        history=case.get("history", 1),
    )
    snapshot = buffer.select("A", req, (76 if "after_selection" in case else 100) * MS)
    for row in case.get("after_selection", []):
        assert publish(row) == "accepted"
    if isinstance(snapshot, str):
        assert snapshot == case["expected"]
    else:
        assert [f.sequence for f in snapshot.frames] == case["expected"]


def task(buffer: ObservationBuffer) -> Job:
    snapshot = buffer.select("A", REQ, 100 * MS)
    assert isinstance(snapshot, Snapshot)
    job = prepare(CELL, snapshot, SPACE, 42)
    assert isinstance(job, Job)
    return job


@pytest.fixture
def camera() -> ObservationBuffer:
    source = ObservationBuffer(MAP, capacity=3)
    assert source.publish(frame(1, 100)) == "accepted"
    return source


@contextmanager
def blocked(camera: ObservationBuffer) -> Generator[tuple[InferenceWorker, Event]]:
    gate = Event()
    started = Event()

    def predict(snapshot: Snapshot) -> JointTarget:
        started.set()
        assert gate.wait(3)
        assert snapshot.frames[0].sequence == 1
        return ACTION

    with InferenceWorker(predict) as worker:
        try:
            assert worker.submit(task(camera))
            assert started.wait(1)
            yield worker, gate
        finally:
            gate.set()


def test_snapshot_retained_during_inference(camera: ObservationBuffer) -> None:
    with blocked(camera) as (worker, gate):
        assert camera.publish(frame(2, 110)) == "accepted"
        gate.set()
        result = worker.take(timeout=1)
        assert isinstance(result, Proposal)
        assert result.job.snapshot.frames[0].sequence == 1


def test_slow_inference_continuing_capture(camera: ObservationBuffer) -> None:
    with blocked(camera) as (worker, _):
        assert not worker.submit(task(camera))
        for i in range(2, 102):
            assert camera.publish(frame(i, 100 + i)) == "accepted"
        latest = camera.select("A", REQ, 201 * MS)
        assert isinstance(latest, Snapshot) and latest.frames[-1].sequence == 101
        assert worker.take() is None


def test_stale_on_inference_result(camera: ObservationBuffer) -> None:
    result = Proposal(task(camera), 100 * MS, 131 * MS, ACTION)
    assert authorize_proposal(CELL, result, LIMITS, 131 * MS) == "stale"


@pytest.mark.parametrize("rust", [False, True])
def test_frozen_inference_watchdog(
    camera: ObservationBuffer, binary: Path, rust: bool
) -> None:
    with executor(binary if rust else None) as send, blocked(camera) as (worker, _):
        assert (
            send(open_session("trial", 7, SPACE, LIMITS, watchdog_timeout_ns=20 * MS))[
                "event"
            ]
            == "opened"
        )
        assert (
            send(dict(heartbeat("trial", "arm", 7, 1, 100 * MS), now_ns=100 * MS))[
                "event"
            ]
            == "heartbeat"
        )
        assert send(dict(op="advance", now_ns=120 * MS))["event"] == "watchdog_expired"
        assert worker.take() is None


def test_cancelled_inference_result(camera: ObservationBuffer) -> None:
    with blocked(camera) as (worker, gate):
        assert not worker.cancel(41)
        assert worker.cancel(42)
        gate.set()
        assert worker.take(timeout=1) == "cancelled"


def test_ownership_change_during_inference(camera: ObservationBuffer) -> None:
    with blocked(camera) as (worker, gate):
        reacquired = Cell(MAP, {"arm": Owned("A", 9)})
        gate.set()
        result = worker.take(timeout=1)
        assert isinstance(result, Proposal)
        assert (
            authorize_proposal(reacquired, result, LIMITS, monotonic_ns())
            == "stale_generation"
        )


def test_camera_freeze_healthy_heartbeat(camera: ObservationBuffer) -> None:
    with executor() as send:
        assert (
            send(open_session("trial", 7, SPACE, LIMITS, watchdog_timeout_ns=20 * MS))[
                "event"
            ]
            == "opened"
        )
        for seq, t in enumerate((100, 115, 130), 1):
            assert (
                send(dict(heartbeat("trial", "arm", 7, seq, t * MS), now_ns=t * MS))[
                    "event"
                ]
                == "heartbeat"
            )
        assert camera.select("A", REQ, 131 * MS) == "stale"


def test_slow_second_observer(camera: ObservationBuffer) -> None:
    slow = camera.select("C", REQ, 100 * MS)
    for i in range(2, 14):
        camera.publish(frame(i, i + 100))
        fast = camera.select("A", REQ, (i + 100) * MS)
        assert isinstance(fast, Snapshot) and fast.frames[-1].sequence == i
    assert isinstance(slow, Snapshot) and slow.frames[-1].sequence == 1
    assert prepare(CELL, slow, SPACE, 42) == "refused"


@pytest.mark.parametrize("rust", [False, True])
def test_expires_in_transit(
    camera: ObservationBuffer, binary: Path, rust: bool
) -> None:
    result = Proposal(task(camera), 100 * MS, 125 * MS, ACTION)
    cmd = authorize_proposal(CELL, result, LIMITS, 125 * MS)
    assert isinstance(cmd, AuthorizedCommand) and cmd.expires_ns == 130 * MS
    assert dispatch_check(CELL, cmd, SPACE, 126 * MS, LIMITS) == "ready"
    with executor(binary if rust else None) as send:
        assert send(open_session("trial", 7, SPACE, LIMITS))["event"] == "opened"
        assert (
            send(dict(op="receive", command=encode(cmd), now_ns=126 * MS))["event"]
            == "received"
        )
        assert send(dict(op="advance", now_ns=130 * MS))["event"] == "expired"
        assert send(dict(op="inspect"))["starts"] == []


@given(st.integers(0, 40))
def test_freshness_cannot_extend_authorization(delay: int) -> None:
    buf = ObservationBuffer(MAP, capacity=1)
    buf.publish(frame(1, 100))
    now = (100 + delay) * MS
    result = authorize_proposal(
        CELL, Proposal(task(buf), 100 * MS, now, ACTION), LIMITS, now
    )
    if delay < 30:
        assert isinstance(result, AuthorizedCommand)
        assert result.expires_ns == min(now + 8 * MS, 130 * MS)
    else:
        assert result == "stale"


def test_capture_clock_and_history_gap(camera: ObservationBuffer) -> None:
    assert (
        camera.publish(Frame("camera", 2, 104 * MS, 106 * MS, 0, "remote"))
        == "wrong_clock"
    )
    assert camera.publish(Frame("camera", 2, 101 * MS, 140 * MS, 0)) == "accepted"
    assert camera.select("A", REQ, 140 * MS) == "stale"
    assert camera.publish(frame(3, 150)) == "accepted"
    assert (
        camera.select(
            "A",
            Requirements(("camera",), 30 * MS, 0, history=2, max_gap_ns=20 * MS),
            150 * MS,
        )
        == "gap"
    )
    current = camera.select("A", REQ, 150 * MS, after=1, fifo=True)
    assert isinstance(current, Snapshot) and current.frames[-1].sequence == 3
    assert camera.select("A", REQ, 150 * MS, after=3) == "missing"


def test_access_and_skew_at_boundary(camera: ObservationBuffer) -> None:
    assert camera.publish(Frame("joint", 1, 110 * MS, 111 * MS, 0.2)) == "accepted"
    req = Requirements(("camera", "joint"), 30 * MS, 10 * MS)
    assert camera.select("C", req, 112 * MS) == "refused"
    assert camera.select("A", req, 110 * MS) == "missing"
    snap = camera.select("A", req, 111 * MS)
    assert isinstance(snap, Snapshot) and snap.fresh_until_ns == 130 * MS


def test_policy_failure_and_reuse(camera: ObservationBuffer) -> None:
    def fail(snapshot: Snapshot) -> JointTarget:
        raise ValueError("policy fault")

    with InferenceWorker(fail) as worker:
        for _ in range(2):
            assert worker.submit(task(camera))
            with pytest.raises(RuntimeError, match="Inference failed"):
                worker.take(timeout=1)
