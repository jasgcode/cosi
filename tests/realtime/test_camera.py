import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from cosi.execution.camera import CameraBank, Layout
from cosi.kernel.observations import Frame, Requirements
from cosi.kernel.resources import Interface, ResourceMap

CASES = json.loads((Path(__file__).parents[1] / "fixtures/camera.json").read_text())
LAYOUT = Layout(2, 1, "rgb8", 8)
READERS = frozenset(("A", "B"))
MAP = ResourceMap(
    "trial",
    tuple(Interface(s, s, "observe") for s in ("wrist", "front")),
    {"wrist": READERS, "front": READERS},
)
REQ = Requirements(("wrist",), 30, 0)
READ_MODES = ("copy", "borrow")
MODES_WITHOUT_PIXEL_READS = (
    READ_MODES if os.getenv("COSI_FULL_MATRIX") == "1" else ("copy",)
)


@pytest.fixture(scope="session")
def camera_binary() -> None:
    subprocess.run(
        ["cargo", "build", "--locked", "--quiet", "-p", "cosi-camera"], check=True
    )


@pytest.fixture(params=["python", "rust"])
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "rust":
        request.getfixturevalue("camera_binary")
        monkeypatch.setenv("COSI_CAMERA_BUILD", "debug")
    return request.param


@pytest.fixture(params=READ_MODES)
def mode(request: pytest.FixtureRequest) -> str:
    return request.param


def trace_modes(case: dict[str, Any]) -> tuple[str, ...]:
    reads_pixels = any(
        step[0] == "get" and isinstance(step[-1], int) for step in case["steps"]
    )
    return READ_MODES if reads_pixels else MODES_WITHOUT_PIXEL_READS


@pytest.mark.parametrize(
    "case,mode",
    [
        pytest.param(case, mode, id=f"{mode}-{case['name']}")
        for case in CASES
        for mode in trace_modes(case)
    ],
)
def test_trace(case: dict[str, Any], engine: str, mode: str) -> None:
    bank = CameraBank(MAP, {"wrist": LAYOUT}, case["capacity"], engine, mode)
    tickets = {}
    refs = {}
    held: dict[str, memoryview] = {}
    for op, key, *args in case["steps"]:
        expected = args[-1] if op == "get" else args[0] if args else None
        if isinstance(expected, dict):
            expected = expected[mode]
        if op in ("put", "begin"):
            frame = Frame(
                "wrist", key, key, key, 0, args[2] if len(args) > 2 else "monotonic"
            )
            if op == "put":
                actual = bank.publish(
                    frame, bytes([key]) * (args[1] if len(args) > 1 else 8)
                )
            else:
                result = bank.reserve(frame)
                if isinstance(result, str):
                    actual = result
                else:
                    tickets[key] = result
                    actual = "reserved"
        elif op == "finish":
            actual = bank.commit(tickets[key], bytes([key]) * 8)
        elif op == "abort":
            actual = bank.abort(tickets[key])
        elif op == "get":
            snap = bank.select(key, REQ, args[0])
            if isinstance(snap, str):
                actual = snap
            else:
                (image,) = snap
                actual = image.frame.sequence
                assert image.layout == LAYOUT and image.pixels.readonly
                refs[actual] = image.ref
                held[key] = image.pixels
                del image, snap
        elif op == "read":
            assert isinstance(expected, int)
            assert held[key].tobytes() == bytes([expected]) * len(held[key])
            continue
        elif op == "slice":
            parent = held[key]
            held[key] = parent[1:]
            parent.release()
            continue
        elif op == "release":
            held.pop(key).release()
            continue
        elif op == "resolve":
            actual = bank.resolve(refs[key])
        else:
            raise AssertionError(op)
        assert actual == expected, (op, key)
    for view in held.values():
        view.release()


@pytest.mark.parametrize(
    "values",
    [
        (0, 1, "rgb8", 1),
        (2, 1, "rgb8", 5),
        (1, 2, "depth", 2),
        (1, 100000000, "16UC1", 2),
    ],
)
def test_invalid_layout(values: tuple[int, int, str, int]) -> None:
    with pytest.raises(ValueError):
        Layout(*values)


def test_atomic_selection(engine: str, mode: str) -> None:
    bank = CameraBank(
        MAP, {"wrist": LAYOUT, "front": Layout(2, 2, "16UC1", 4, True)}, 3, engine, mode
    )
    both = Requirements(("wrist", "front"), 30, 3)
    assert bank.publish(Frame("wrist", 1, 1, 1, 0), b"a" * 8) == "accepted"
    assert bank.select("A", both, 2) == "missing"
    assert bank.publish(Frame("front", 1, 5, 5, 0), b"b" * 8) == "accepted"
    assert bank.select("A", both, 5) == "skew"
    assert bank.publish(Frame("wrist", 2, 8, 8, 0), b"c" * 8) == "accepted"
    snap = bank.select("A", both, 8)
    assert not isinstance(snap, str)
    assert [image.frame.sequence for image in snap] == [2, 1]
    assert snap[1].layout.big_endian
    for image in snap:
        image.pixels.release()
    history = Requirements(("wrist",), 30, 0, history=2, max_gap_ns=4)
    assert bank.select("A", history, 8) == "gap"


def test_sequence_and_capacity(engine: str, mode: str) -> None:
    bank = CameraBank(MAP, {"wrist": LAYOUT}, 2, engine, mode)
    assert bank.publish(Frame("wrist", 1, 2, 1, 0), bytes(8)) == "future_capture"
    assert bank.publish(Frame("wrist", 1, 1, 2, 0), bytes(8)) == "accepted"
    assert bank.select("A", REQ, 2, after=1) == "missing"
    assert (
        bank.select("A", Requirements(("wrist",), 30, 0, history=3), 2)
        == "insufficient_capacity"
    )
    assert bank.publish(Frame("wrist", 2, 2, 3, 0), b"x" * 8) == "accepted"
    pair = bank.select("A", Requirements(("wrist",), 30, 0, history=2), 3)
    assert not isinstance(pair, str)
    assert [bytes(i.pixels) for i in pair] == [bytes(8), b"x" * 8]
    pair[0].pixels.release()
    assert bank.select("A", REQ, 3) == "busy"
    pair[1].pixels.release()
    assert bank.select("A", REQ, 3, after=2) == "missing"


def test_concurrent_reader(engine: str, mode: str) -> None:
    from concurrent.futures import ThreadPoolExecutor

    bank = CameraBank(MAP, {"wrist": LAYOUT}, 3, engine, mode)
    assert bank.publish(Frame("wrist", 1, 1, 1, 0), bytes(8)) == "accepted"
    held = bank.select("A", REQ, 1)
    assert not isinstance(held, str)
    view = held[0].pixels.cast("H")
    held[0].pixels.release()

    def capture() -> None:
        for i in range(2, 202):
            assert (
                bank.publish(Frame("wrist", i, i, i, 0), bytes([i]) * 8) == "accepted"
            )

    with ThreadPoolExecutor(1) as worker:
        worker.submit(capture).result(timeout=3)
    assert bytes(view) == bytes(8)
    view.release()
    assert bank.select("A", REQ, 201, after=201) == "missing"


def test_replay(engine: str, mode: str) -> None:
    from cosi_perf.camera_stress import replay

    row = replay(engine, mode, "pair", 8, True)
    assert row["verified"] == 16
    assert row["capture_bytes"] == 8 * 2 * 640 * 480 * 3
    assert row["copy_bytes"] == (row["capture_bytes"] if mode == "copy" else 0)


def test_cancellation_keeps_pixels_until_callback_returns(
    engine: str, mode: str
) -> None:
    from threading import Event

    from cosi.execution.streaming import InferenceWorker
    from cosi.kernel.actions import JointTarget
    from cosi.kernel.observations import Job, Snapshot
    from cosi_perf.shared import MS, SPACE

    bank = CameraBank(MAP, {"wrist": LAYOUT}, 2, engine, mode)
    frame = Frame("wrist", 1, 1, 1, 0)
    assert bank.publish(frame, b"a" * 8) == "accepted"
    acquired = Event()
    resume = Event()
    read_ok = Event()

    def policy(snapshot: Snapshot) -> JointTarget:
        batch = bank.select(snapshot.actor, REQ, snapshot.selected_ns)
        assert not isinstance(batch, str)
        with batch[0].pixels as pixels:
            acquired.set()
            assert resume.wait(3)
            if bytes(pixels) == b"a" * 8:
                read_ok.set()
        return JointTarget(SPACE, (0, 0, 0), MS)

    with InferenceWorker(policy) as worker:
        assert worker.submit(
            Job(1, Snapshot(1, "trial", "A", 1, (frame,), 31), SPACE, 7)
        )
        try:
            assert acquired.wait(2)
            assert worker.cancel(1)
            assert bank.publish(Frame("wrist", 2, 2, 2, 0), b"b" * 8) == "accepted"
            assert bank.publish(Frame("wrist", 3, 3, 3, 0), b"c" * 8) == (
                "full" if mode == "borrow" else "accepted"
            )
        finally:
            resume.set()
        assert worker.take(timeout=2) == "cancelled"
        assert read_ok.is_set()
        assert bank.publish(Frame("wrist", 4, 4, 4, 0), b"d" * 8) == "accepted"


@pytest.mark.parametrize("mode", MODES_WITHOUT_PIXEL_READS)
def test_failed_write_and_foreign_ticket(engine: str, mode: str) -> None:
    bank = CameraBank(MAP, {"wrist": LAYOUT}, 2, engine, mode)
    other = CameraBank(MAP, {"wrist": LAYOUT}, 2, engine, mode)
    frame = Frame("wrist", 1, 1, 1, 0)
    first = bank.reserve(frame)
    second = other.reserve(frame)
    assert not isinstance(first, str) and not isinstance(second, str)
    assert other.commit(first, bytes(8)) == "invalid_ticket"
    assert other.commit(second, bytes(8)) == "accepted"
    assert bank.commit(first, bytes(1)) == "size"
    assert bank.publish(frame, bytes(8)) == "accepted"
    assert other.resolve(first.ref) == "stale_reference"
    assert bank.resolve(second.ref) == "stale_reference"


def test_profiler_retaining_local_variables(engine: str, mode: str) -> None:
    import sys
    from types import FrameType

    bank = CameraBank(MAP, {"wrist": LAYOUT}, 2, engine, mode)
    retained = []

    def save(frame: FrameType, event: str, arg: object) -> None:
        if frame.f_code is CameraBank.select.__code__ and event == "return":
            retained.append(frame)

    previous = sys.getprofile()
    try:
        sys.setprofile(save)
        for i in range(1, 5):
            assert bank.publish(Frame("wrist", i, i, i, 0), bytes(8)) == "accepted"
            result = bank.select("A", REQ, i)
            assert not isinstance(result, str)
            result[0].pixels.release()
    finally:
        sys.setprofile(previous)
    assert len(retained) == 4


def test_shared_cursor_waits_for_every_source() -> None:
    from cosi.execution.streaming import ObservationBuffer
    from cosi.kernel.observations import Snapshot

    both = Requirements(("wrist", "front"), 30, 3)
    images = CameraBank(MAP, {"wrist": LAYOUT, "front": LAYOUT}, 3, "python", "borrow")
    scalars = ObservationBuffer(MAP, 3)
    for frame in (Frame("wrist", 2, 2, 2, 0), Frame("front", 1, 1, 1, 0)):
        assert images.publish(frame, bytes(8)) == scalars.publish(frame) == "accepted"
    assert (
        images.select("A", both, 2, after=1)
        == scalars.select("A", both, 2, after=1)
        == "missing"
    )
    frame = Frame("front", 2, 3, 3, 0)
    assert images.publish(frame, bytes(8)) == scalars.publish(frame) == "accepted"
    pair = images.select("A", both, 3, after=1)
    snapshot = scalars.select("A", both, 3, after=1)
    assert isinstance(snapshot, Snapshot) and not isinstance(pair, str)
    assert tuple(image.frame for image in pair) == snapshot.frames
    for image in pair:
        image.pixels.release()
    with pytest.raises(ValueError, match="FIFO"):
        scalars.select("A", both, 3, fifo=True)
