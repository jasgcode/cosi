import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.execution.client import Message, executor
from cosi.execution.pack import Config, Pack
from cosi.execution.protocol import heartbeat, open_session
from cosi.kernel.authorization import ExecutionLimits
from cosi_experiments.shared import SPACE

CASES = json.loads((Path(__file__).parents[1] / "fixtures/watchdog.json").read_text())
SCOPE = dict(session="load", resource="arm", generation=7)
LIMITS = ExecutionLimits(20, 100, 1)
COMMAND = dict(
    **SCOPE,
    id=42,
    owner="A",
    space=SPACE.id,
    positions_rad=[0, 0, 0],
    issued_ns=0,
    not_before_ns=0,
    expires_ns=100,
    hold_ns=19,
)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
@pytest.mark.parametrize("engine", ["python", "rust"])
def test_watchdog_trace(binary: Path, engine: str, case: Message) -> None:
    session = open_session(
        "load", 7, SPACE, LIMITS, preempt_latency_ns=case.get("latency", 1)
    )
    if case.get("timeout", 6):
        session["watchdog_timeout_ns"] = 6
    with executor(binary if engine == "rust" else None) as send:
        assert send(session) == {"event": "opened"}
        for now, op, changes, event in case["steps"]:
            msg: Message = dict(op=op, now_ns=now)
            if op == "heartbeat":
                msg.update({**SCOPE, "issued_ns": now, "sequence": 1, **changes})
            elif op == "receive":
                msg["command"] = {**COMMAND, **changes}
            elif op == "retire":
                msg.update({**SCOPE, "generation": 8})
            reply = send(msg)
            assert (reply["event"], reply.get("at_ns")) == (event, now)
            if event in ("started", "completed", "preempted"):
                assert reply["id"] == 42
        log = send({"op": "inspect"})
        assert [c["id"] for c in log["starts"]] == case["starts"]
        assert log["outstanding_ns"] == 0
        if case.get("timeout", 6):
            trip = None
            if "trip" in case:
                trip = dict(
                    event="watchdog_expired",
                    at_ns=case["trip"],
                    discarded_id=case.get("discarded"),
                    running_id=case.get("running"),
                )
            assert log["watchdog"] == dict(deadline_ns=case.get("deadline"), trip=trip)


@pytest.mark.parametrize("rust", [False, True])
def test_guard_rearms_only_after_clean_retirement(binary: Path, rust: bool) -> None:
    with executor(binary if rust else None) as send:
        session = open_session("load", 7, SPACE, LIMITS, watchdog_timeout_ns=6)
        assert send(session) == {"event": "opened"}
        assert (
            send(dict(**heartbeat("load", "arm", 7, 1, 0), now_ns=0))["event"]
            == "heartbeat"
        )
        assert (
            send(
                dict(
                    op="retire", session="load", resource="arm", generation=8, now_ns=1
                )
            )["event"]
            == "retired"
        )
        command = {**COMMAND, "generation": 8, "owner": "B"}
        assert (
            send(dict(op="receive", command=command, now_ns=1))["event"]
            == "watchdog_unarmed"
        )
        assert (
            send(dict(**heartbeat("load", "arm", 7, 2, 2), now_ns=2))["event"]
            == "stale_generation"
        )
        assert (
            send(dict(**heartbeat("load", "arm", 8, 1, 3), now_ns=3))["event"]
            == "heartbeat"
        )
        assert (
            send(dict(op="receive", command=command, now_ns=6))["event"] == "received"
        )
        assert send(dict(op="advance", now_ns=6))["event"] == "started"


@pytest.mark.parametrize("rust", [False, True])
def test_malformed_or_overflowing_heartbeat_cannot_arm(
    binary: Path, rust: bool
) -> None:
    with executor(binary if rust else None) as send:
        session = open_session("load", 7, SPACE, LIMITS, watchdog_timeout_ns=6)
        for invalid in (False, None, -1, 2**64):
            assert send({**session, "watchdog_timeout_ns": invalid}) == {
                "event": "invalid_message"
            }
        assert send(session) == {"event": "opened"}
        beat = heartbeat("load", "arm", 7, 1, 0)
        for changes in (
            {"issued_ns": True},
            {"sequence": -1},
            {"watchdog_timeout_ns": 100},
            {"sequence": 2**64},
        ):
            assert send({**beat, **changes, "now_ns": 0}) == {
                "event": "invalid_message"
            }
        now = 2**64 - 4
        assert (
            send({**beat, "issued_ns": now, "now_ns": now})["event"]
            == "invalid_heartbeat"
        )
        assert send({"op": "inspect"})["watchdog"]["deadline_ns"] is None


@given(
    delays=st.lists(st.integers(0, 8), min_size=1, max_size=15),
    timeout=st.integers(1, 9),
)
def test_heartbeat_traces_never_reopen_expired_pack(
    delays: list[int], timeout: int
) -> None:
    pack = Pack(
        Config(
            "load",
            "arm",
            7,
            "arm.absolute.v1",
            [[-1, 1]],
            20,
            100,
            watchdog_timeout_ns=timeout,
        )
    )
    t = 0
    deadline = None
    tripped = False
    for seq, delay in enumerate(delays):
        issue = t
        t += delay
        reply = pack.handle(dict(**heartbeat("load", "arm", 7, seq, issue), now_ns=t))
        if tripped or (deadline is not None and t >= deadline):
            tripped = True
            assert reply["event"] == "watchdog_expired"
        elif delay >= timeout or (deadline is not None and issue + timeout == deadline):
            assert reply["event"] == "stale_heartbeat"
        else:
            assert reply["event"] == "heartbeat"
            deadline = issue + timeout
        assert pack.watchdog.deadline_ns == deadline
