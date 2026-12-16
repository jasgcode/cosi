from dataclasses import replace
from pathlib import Path
from time import monotonic_ns, sleep

import pytest

from cosi.execution.client import Message, executor
from cosi.execution.protocol import heartbeat, open_session
from cosi.kernel.authorization import ExecutionLimits
from cosi_experiments.shared import MS, SPACE


@pytest.mark.parametrize("rust", [False, True])
@pytest.mark.parametrize("disconnect", [False, True])
def test_watchdog_stops_without_supervisor(
    binary: Path, rust: bool, disconnect: bool
) -> None:
    space = replace(SPACE, max_hold_ns=500 * MS)
    session = open_session(
        "load",
        7,
        space,
        ExecutionLimits(500 * MS, 1000 * MS),
        preempt_latency_ns=MS,
        watchdog_timeout_ns=100 * MS,
    )
    closed: list[Message] = []
    with executor(
        binary if rust else None, realtime=True, on_close=closed.append
    ) as send:
        assert send(session) == {"event": "opened"}
        t = monotonic_ns()
        beat = heartbeat("load", "arm", 7, 1, t)
        assert send({**beat, "now_ns": t}) == {"event": "invalid_message"}
        assert send(beat)["event"] == "heartbeat"
        cmd = dict(
            session="load",
            resource="arm",
            generation=7,
            owner="A",
            space=SPACE.id,
            positions_rad=[0, 0, 0],
            issued_ns=t,
            not_before_ns=t,
            expires_ns=t + 1000 * MS,
            hold_ns=500 * MS,
        )
        for key in (42, 43):
            assert (
                send(dict(op="receive", command={**cmd, "id": key}))["event"]
                == "received"
            )
        if not disconnect:
            sleep(0.2)
            wake = monotonic_ns()
            log = send(dict(op="inspect"))
            start, trip, end = log["events"]
            assert start["event"] == "started" and start["id"] == 42
            assert t + 100 * MS <= trip["at_ns"] < end["at_ns"] < wake
            assert log["watchdog"]["trip"] == trip
            assert (
                send(heartbeat("load", "arm", 7, 2, wake))["event"]
                == "watchdog_expired"
            )
            assert [c["id"] for c in log["starts"]] == [42]
    (report,) = closed
    trip = report["trip"]
    assert trip["event"] == ("disconnected" if disconnect else "watchdog_expired")
    assert (trip["running_id"], trip["discarded_id"]) == (42, 43)
    terminal = report["terminal"]
    assert terminal["event"] == "preempted" and terminal["id"] == 42
    assert terminal["at_ns"] >= trip["at_ns"] + MS


@pytest.mark.parametrize("rust", [False, True])
def test_idle_watchdog_wakes_independently(binary: Path, rust: bool) -> None:
    with executor(binary if rust else None, realtime=True) as send:
        session = open_session(
            "load",
            7,
            SPACE,
            ExecutionLimits(20 * MS, 100 * MS),
            watchdog_timeout_ns=50 * MS,
        )
        assert send(session) == {"event": "opened"}
        t = monotonic_ns()
        assert send(heartbeat("load", "arm", 7, 1, t))["event"] == "heartbeat"
        sleep(0.15)
        wake = monotonic_ns()
        (trip,) = send({"op": "inspect"})["events"]
        assert trip["event"] == "watchdog_expired"
        assert t + 50 * MS <= trip["at_ns"] < wake
