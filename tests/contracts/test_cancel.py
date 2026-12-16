import json
from pathlib import Path

import pytest

from cosi.execution.client import Message, executor
from cosi.execution.protocol import encode, open_session
from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import AuthorizedCommand, ExecutionLimits, authorize
from cosi_experiments.shared import CELL, MS, SPACE

LIMITS = ExecutionLimits(5 * MS, 8 * MS, MS)
CANCEL = dict(op="cancel", session="load", resource="arm", generation=7, id=42)


def command() -> AuthorizedCommand:
    approval = authorize(
        CELL,
        "A",
        JointTarget(SPACE, (0, 0, 0), 4 * MS),
        SPACE,
        LIMITS,
        command_id=42,
        now_ns=0,
        expires_ns=8 * MS,
    )
    assert isinstance(approval, AuthorizedCommand)
    return approval


@pytest.mark.parametrize("rust", [False, True])
@pytest.mark.parametrize("queued", [False, True])
def test_cancel_before_start_is_idempotent_and_scoped(
    binary: Path, rust: bool, queued: bool
) -> None:
    cmd = encode(command())
    with executor(binary if rust else None) as send:
        assert send(open_session("load", 7, SPACE, LIMITS))["event"] == "opened"
        if queued:
            assert (
                send(dict(op="receive", now_ns=0, command=cmd))["event"] == "received"
            )
        for t in (1, 2):
            assert send(dict(**CANCEL, now_ns=t)) == dict(
                event="cancelled_before_start", id=42, at_ns=t
            )
        assert (
            send(dict(op="receive", now_ns=3, command=cmd))["event"]
            == "cancelled_before_start"
        )
        assert (
            send(dict(op="receive", now_ns=4, command={**cmd, "id": 43}))["event"]
            == "received"
        )
        assert send(dict(op="advance", now_ns=5))["id"] == 43
        assert send({"op": "inspect"})["starts"] == [{**cmd, "id": 43}]


@pytest.mark.parametrize("rust", [False, True])
def test_default_running_hold_cannot_be_cancelled(binary: Path, rust: bool) -> None:
    cmd = encode(command())
    with executor(binary if rust else None) as send:
        assert send(open_session("load", 7, SPACE, LIMITS))["event"] == "opened"
        assert send(dict(op="receive", now_ns=0, command=cmd))["event"] == "received"
        assert send(dict(op="advance", now_ns=0))["event"] == "started"
        assert send(dict(**CANCEL, now_ns=1))["event"] == "already_running"
        assert (
            send(dict(op="receive", command={**cmd, "id": 43}, now_ns=2))["event"]
            == "received"
        )
        assert (
            send({**CANCEL, "id": 43, "now_ns": 3})["event"] == "cancelled_before_start"
        )
        assert send(dict(op="advance", now_ns=4 * MS))["event"] == "completed"
        assert send(dict(**CANCEL, now_ns=4 * MS))["event"] == "already_terminal"
        assert send(dict(op="advance", now_ns=4 * MS))["event"] == "idle"
        assert send({"op": "inspect"})["starts"] == [cmd]


@pytest.mark.parametrize("rust", [False, True])
def test_wrong_scope_and_old_generation_cannot_cancel(binary: Path, rust: bool) -> None:
    cmd = encode(command())
    with executor(binary if rust else None) as send:
        assert send(open_session("load", 7, SPACE, LIMITS))["event"] == "opened"
        for changes, event in [
            ({"generation": 8}, "stale_generation"),
            ({"resource": "leg"}, "wrong_resource"),
            ({"session": "other"}, "wrong_session"),
            ({"id": False}, "invalid_message"),
        ]:
            assert send({**CANCEL, **changes, "now_ns": 0})["event"] == event
        assert send(dict(op="receive", now_ns=0, command=cmd))["event"] == "received"
        assert (
            send(
                dict(
                    op="retire", session="load", resource="arm", generation=8, now_ns=1
                )
            )["event"]
            == "retired"
        )
        assert send(dict(**CANCEL, now_ns=2))["event"] == "stale_generation"


def test_only_current_owner_can_cancel_an_authorized_command() -> None:
    from cosi.execution.protocol import cancel_request
    from cosi.kernel.resources import handoff
    from cosi.kernel.step import Revoke

    assert cancel_request(CELL, "A", command()) == CANCEL
    assert cancel_request(CELL, "B", command()) == "refused"
    cell = handoff(CELL, SPACE.interface, Revoke("A", "B")).cell
    assert cancel_request(cell, "A", command()) == "revoked"


def test_missing_cancellation_report_leaves_outcome_unknown() -> None:
    from cosi.execution.protocol import Evidence

    evidence = Evidence()
    evidence.observe({"event": "received", "id": 42})
    assert evidence.execution(42) == "unknown"
    evidence.observe({"event": "cancelled_before_start", "id": 42})
    assert evidence.execution(42) == "cancelled_before_start"
    evidence.observe({"event": "already_running", "id": 43})
    assert evidence.execution(43) == "started"
    evidence.observe({"event": "completed", "id": 43})
    evidence.observe({"event": "already_running", "id": 43})
    assert evidence.execution(43) == "completed"


CASES = json.loads((Path(__file__).parents[1] / "fixtures/preemption.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
@pytest.mark.parametrize("rust", [False, True])
def test_active_preemption(binary: Path, rust: bool, case: Message) -> None:
    cmd = encode(command())
    with executor(binary if rust else None) as send:
        session = open_session(
            "load", 7, SPACE, LIMITS, preempt_latency_ns=case.get("latency_ns", MS)
        )
        assert send(session) == {"event": "opened"}
        assert send(dict(op="receive", now_ns=0, command=cmd))["event"] == "received"
        assert send(dict(op="advance", now_ns=0)) == dict(
            event="started", id=42, at_ns=0
        )
        for now, op, changes, expected in case["steps"]:
            request: Message = dict(op=op, now_ns=now)
            if op == "receive":
                request["command"] = {**cmd, **changes}
            elif op == "cancel":
                request.update({**CANCEL, **changes})
            elif op == "retire":
                request.update(session="load", resource="arm", generation=8)
                request.update(changes)
            assert send(request) == {**expected, "at_ns": now}
        log = send({"op": "inspect"})
        assert [c["id"] for c in log["starts"]] == case["starts"]
        assert log["outstanding_ns"] == 0


@pytest.mark.parametrize("rust", [False, True])
def test_latency_is_only_configurable_at_open(binary: Path, rust: bool) -> None:
    with executor(binary if rust else None) as send:
        session = open_session("load", 7, SPACE, LIMITS)
        for invalid in (True, -1, 2**64, None):
            assert send({**session, "preempt_latency_ns": invalid}) == {
                "event": "invalid_message"
            }
        assert send(session) == {"event": "opened"}
        assert send(dict(**CANCEL, now_ns=0, preempt_latency_ns=1)) == {
            "event": "invalid_message"
        }


@pytest.mark.parametrize("outcome", ["completed", "overrun", "preempted"])
def test_stop_acknowledgement_is_nonterminal(outcome: str) -> None:
    from cosi.execution.protocol import Evidence

    evidence = Evidence()
    for event in ("started", "cancelling", "started"):
        evidence.observe(dict(event=event, id=42))
    assert evidence.execution(42) == "cancelling"
    for event in (outcome, "cancelling", "already_running"):
        evidence.observe(dict(event=event, id=42))
    assert evidence.execution(42) == outcome
