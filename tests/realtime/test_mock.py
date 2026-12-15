import json
from collections.abc import Iterator
from pathlib import Path
from time import monotonic_ns, sleep

import pytest

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import open_session
from cosi.execution.stress import measure, retirement, worker
from cosi.kernel.actions import JointSpace
from cosi.kernel.authorization import ExecutionLimits

MS = 1_000_000
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SPACE = JointSpace(**json.loads((FIXTURES / "actions.json").read_text())["space"])


@pytest.fixture(params=["python", "rust"])
def live(request: pytest.FixtureRequest, binary: Path) -> Iterator[Exchange]:
    with executor(binary if request.param == "rust" else None, realtime=True) as send:
        assert send(
            open_session(
                "trial", 7, SPACE, ExecutionLimits(SPACE.max_hold_ns, 1000 * MS)
            )
        ) == {"event": "opened"}
        yield send


def target(key: int = 42, window_ms: int = 1000) -> Message:
    t = monotonic_ns()
    return dict(
        id=key,
        session="trial",
        resource="arm",
        owner="A",
        generation=7,
        space=SPACE.id,
        positions_rad=[0.25, -0.5, 0.75],
        hold_ns=5 * MS,
        issued_ns=t,
        not_before_ns=t,
        expires_ns=t + window_ms * MS,
    )


@pytest.mark.parametrize("valid", [False, True])
def test_executor_progresses_during_silence(live: Exchange, valid: bool) -> None:
    cmd = target(window_ms=1000 if valid else 80)
    reply = live(dict(op="receive", command=cmd, delay_ns=110 * MS))
    assert reply["event"] == "received"
    before = monotonic_ns()
    sleep(0.22)
    after = monotonic_ns()
    history = live({"op": "inspect"})
    events = history["events"]
    assert [e["event"] for e in events] == (
        ["started", "completed"] if valid else ["expired"]
    )
    assert all(before < e["at_ns"] < after and e["id"] == 42 for e in events)
    if valid:
        assert events[0]["at_ns"] >= reply["at_ns"] + 110 * MS
    assert history["starts"] == ([cmd] if valid else [])
    if valid:
        assert events[1]["at_ns"] >= events[0]["at_ns"] + cmd["hold_ns"]
    else:
        assert events[0]["at_ns"] >= cmd["expires_ns"]


def test_realtime_clock_cannot_be_injected(live: Exchange) -> None:
    assert live(dict(op="advance", now_ns=0)) == {"event": "invalid_message"}
    assert live(dict(op="receive", now_ns=0, command=target())) == {
        "event": "invalid_message"
    }
    assert live(dict(op="receive", delay_ns=-1, command=target())) == {
        "event": "invalid_message"
    }


def test_retirement_cancels_future_wakeup(live: Exchange) -> None:
    cmd = target()
    assert (
        live(dict(op="receive", command=cmd, delay_ns=100 * MS))["event"] == "received"
    )
    receipt = live(dict(op="retire", session="trial", resource="arm", generation=8))
    assert receipt["event"] == "retired"
    assert live(dict(op="receive", command=target(43)))["event"] == "stale_generation"
    sleep(0.13)
    assert live({"op": "inspect"})["starts"] == []


def test_duplicate_does_not_extend_delay(live: Exchange) -> None:
    cmd = target()
    assert (
        live(dict(op="receive", command=cmd, delay_ns=40 * MS))["event"] == "received"
    )
    assert (
        live(dict(op="receive", command=cmd, delay_ns=900 * MS))["event"] == "duplicate"
    )
    sleep(0.15)
    history = live({"op": "inspect"})
    assert [e["event"] for e in history["events"]] == ["started", "completed"]
    assert history["starts"] == [cmd]


@pytest.mark.parametrize("rust", [False, True])
@pytest.mark.parametrize("latency", [0, MS])
def test_measured_handoff(binary: Path, rust: bool, latency: int) -> None:
    limits = ExecutionLimits(20 * MS, 1000 * MS)
    with worker(
        binary if rust else None, None, limits, preempt_latency_ns=latency
    ) as send:
        sample = retirement(send, 20, 5, limits, preempt_latency_ns=latency)
    assert sample["invalidation_us"] >= 5000
    if sample["outcome"] == "preempted":
        assert latency and sample["draining"]
        assert (
            round((sample["last_effect_us"] - sample["invalidation_us"]) * 1000)
            >= latency
        )
    elif not sample["cancelled"]:
        assert round((sample["last_effect_us"] - sample["start_us"]) * 1000) >= 20 * MS


@pytest.mark.parametrize("rust", [False, True])
def test_load_counts_every_attempt(binary: Path, rust: bool) -> None:
    limits = ExecutionLimits(5 * MS, 8 * MS)
    with worker(binary if rust else None, None, limits) as send:
        report = measure(send, 1000, 100, 20, 1, limits)
    assert report["peak_outstanding_ns"] <= MS
    assert sum(report["outcomes"].values()) == report["attempts"] == 100
    assert report["outcomes"]["supervisor_late"] >= 20
    assert report["late_completions"] <= report["starts"]


def test_expiry_frees_a_delayed_slot_without_another_message(live: Exchange) -> None:
    cmd = target(window_ms=80)
    assert (
        live(dict(op="receive", command=cmd, delay_ns=900 * MS))["event"] == "received"
    )
    sleep(0.18)
    wake = monotonic_ns()
    history = live(dict(op="inspect"))
    assert history["starts"] == []
    assert history["outstanding_ns"] == 0
    assert [r["event"] for r in history["events"]] == ["expired"]
    assert cmd["expires_ns"] <= history["events"][0]["at_ns"] < wake
    assert live(dict(op="receive", command=target(43)))["event"] == "received"


@pytest.mark.parametrize("queued", [False, True])
def test_individual_cancellation_survives_silence(live: Exchange, queued: bool) -> None:
    cmd = target()
    cancel = dict(op="cancel", id=42, generation=7, session="trial", resource="arm")
    if queued:
        assert (
            live(dict(op="receive", command=cmd, delay_ns=150 * MS))["event"]
            == "received"
        )
    assert live({**cancel, "now_ns": 0}) == {"event": "invalid_message"}
    assert live(cancel)["event"] == "cancelled_before_start"
    assert live(cancel)["event"] == "cancelled_before_start"
    assert live(dict(op="receive", command=cmd))["event"] == "cancelled_before_start"
    next_cmd = target(43)
    assert live(dict(op="receive", command=next_cmd))["event"] == "received"
    sleep(0.2)
    log = live(dict(op="inspect"))
    assert log["starts"] == [next_cmd]
    assert [e["id"] for e in log["events"]] == [43, 43]
    assert log["outstanding_ns"] == 0


@pytest.mark.parametrize("rust", [False, True])
@pytest.mark.parametrize("op", ["cancel", "retire"])
def test_active_stop_wakes_during_silence(binary: Path, rust: bool, op: str) -> None:
    from dataclasses import replace

    space = replace(SPACE, max_hold_ns=500 * MS)
    limits = ExecutionLimits(space.max_hold_ns, 1000 * MS)
    with executor(binary if rust else None, realtime=True) as send:
        session = open_session("trial", 7, space, limits, preempt_latency_ns=MS)
        assert send(session) == {"event": "opened"}
        cmd = {**target(), "hold_ns": space.max_hold_ns}
        assert send(dict(op="receive", command=cmd))["event"] == "received"
        request: Message = dict(op=op, session="trial", resource="arm", generation=8)
        if op == "cancel":
            request.update(id=42, generation=7)
        receipt = send(request)
        assert receipt["event"] == ("cancelling" if op == "cancel" else "draining")
        sleep(0.1)
        wake = monotonic_ns()
        log = send(dict(op="inspect"))
        assert log["starts"] == [cmd]
        start, stop = log["events"]
        assert start["event"] == "started"
        assert stop == dict(event="preempted", at_ns=stop["at_ns"], id=42)
        assert start["at_ns"] <= receipt["at_ns"]
        assert receipt["at_ns"] + MS <= stop["at_ns"] < wake
        assert stop["at_ns"] < start["at_ns"] + cmd["hold_ns"]
        assert log["outstanding_ns"] == 0
        assert send(request)["event"] == (
            "already_terminal" if op == "cancel" else "retired"
        )
