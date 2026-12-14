import json
from collections.abc import Iterator
from pathlib import Path
from time import monotonic_ns, sleep

import pytest

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import open_session
from cosi.execution.stress import measure, retirement, worker
from cosi.kernel.actions import JointSpace

MS = 1_000_000
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SPACE = JointSpace(**json.loads((FIXTURES / "actions.json").read_text())["space"])


@pytest.fixture(params=["python", "rust"])
def live(request: pytest.FixtureRequest, binary: Path) -> Iterator[Exchange]:
    with executor(binary if request.param == "rust" else None, realtime=True) as send:
        assert send(open_session("trial", 7, SPACE)) == {"event": "opened"}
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
def test_measured_handoff(binary: Path, rust: bool) -> None:
    with worker(binary if rust else None, None) as send:
        sample = retirement(send, 20, 5)
    assert sample["invalidation_us"] >= 5000
    if not sample["cancelled"]:
        assert round((sample["last_effect_us"] - sample["start_us"]) * 1000) >= 20 * MS


@pytest.mark.parametrize("rust", [False, True])
def test_load_counts_every_attempt(binary: Path, rust: bool) -> None:
    with worker(binary if rust else None, None) as send:
        report = measure(send, 1000, 100, 20, 1)
    assert sum(report["outcomes"].values()) == report["attempts"] == 100
    assert report["outcomes"]["supervisor_late"] >= 20
    assert report["late_completions"] <= report["starts"]
