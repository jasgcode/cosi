import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import Evidence, encode, open_session
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import (
    AuthorizedCommand,
    ExecutionLimits,
    authorize,
    dispatch_check,
)
from cosi.kernel.resources import (
    Cell,
    Interface,
    ResourceMap,
    confirm_retirement,
    handoff,
)
from cosi.kernel.step import Owned, RequestGrant, Revoke

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures"
SCENARIOS = json.loads((FIXTURES / "execution.json").read_text())
SPACE = JointSpace(**json.loads((FIXTURES / "actions.json").read_text())["space"])
INITIAL = SCENARIOS["initial"]
MS = 1_000_000
LIMITS = ExecutionLimits(SPACE.max_hold_ns, 100 * MS)
ACTION = JointTarget(SPACE, tuple(INITIAL["positions_rad"]), INITIAL["hold_ms"] * MS)


@pytest.fixture
def workers(binary: Path) -> Iterator[Exchange]:
    with executor() as python, executor(binary) as rust:

        def send(message: Message) -> Message:
            reference = python(message)
            assert rust(message) == reference, message
            return reference

        assert send(
            open_session(INITIAL["session"], INITIAL["generation"], SPACE, LIMITS)
        ) == {"event": "opened"}
        yield send


def initial_cell() -> Cell:
    interface = Interface(SPACE.interface, SPACE.resource, "control")
    config = ResourceMap(INITIAL["session"], (interface,), {})
    return Cell(
        config, {SPACE.resource: Owned(INITIAL["owner"], INITIAL["generation"])}
    )


@pytest.mark.parametrize("case", SCENARIOS["cases"], ids=lambda case: case["id"])
def test_execution(case: Message, workers: Exchange) -> None:
    assert SPACE.id == INITIAL["space"]
    cell = initial_cell()
    approved: dict[int, AuthorizedCommand] = {}
    sent: dict[int, Message] = {}
    observed = Evidence()
    retirement = None
    steps: list[Message] = case["steps"]
    if case.get("in_flight"):
        steps = [
            {"op": "approve", "at_ms": 10, "expect": "approved"},
            {"op": "dispatch", "at_ms": 12, "expect": "dispatched"},
            *steps,
        ]
    for item in steps:
        now = item["at_ms"] * MS
        key = item.get("id", 42)
        op = item["op"]
        if op == "approve":
            decision = authorize(
                cell,
                item.get("actor", "A"),
                ACTION,
                SPACE,
                LIMITS,
                command_id=key,
                now_ns=now,
                expires_ns=INITIAL["expires_ms"] * MS,
            )
            if isinstance(decision, AuthorizedCommand):
                approved[key] = decision
                result = "approved"
            else:
                result = decision
        elif op == "dispatch":
            result = dispatch_check(cell, approved[key], SPACE, now, LIMITS)
            if result == "ready":
                sent[key] = encode(approved[key])
                result = "dispatched"
        elif op in ("revoke", "grant"):
            event = Revoke("A", "B") if op == "revoke" else RequestGrant("B")
            transition = handoff(cell, SPACE.interface, event)
            cell, result = transition.cell, transition.outcome
        elif op == "confirm":
            assert retirement is not None
            transition = confirm_retirement(
                cell,
                retirement["session"],
                retirement["resource"],
                retirement["generation"],
            )
            cell, result = transition.cell, transition.outcome
        else:
            message: Message = {"op": op, "now_ns": now}
            if op == "receive":
                message["command"] = {**sent[key], **item.get("change", {})}
            if op == "retire":
                message.update(
                    session=INITIAL["session"], resource=SPACE.resource, generation=8
                )
            report = workers(message)
            result = report["event"]
            assert report["at_ns"] == now
            if result == "retired":
                retirement = report
            if not item.get("drop"):
                observed.observe(report)
        assert result == item["expect"], item
    assert workers({"op": "inspect"})["starts"] == [sent[k] for k in case["starts"]]
    if "observed_execution" in case:
        assert observed.execution(42) == case["observed_execution"]


def command(key: int = 42, **changes: Any) -> Message:
    result = authorize(
        initial_cell(),
        "A",
        ACTION,
        SPACE,
        LIMITS,
        command_id=key,
        now_ns=10 * MS,
        expires_ns=100 * MS,
    )
    assert isinstance(result, AuthorizedCommand)
    return {**encode(result), **changes}


def test_retirement_invalidates_the_queue_before_confirming(workers: Exchange) -> None:
    def send(op: str, t: int, **fields: Any) -> str:
        return workers(dict(op=op, now_ns=t * MS, **fields))["event"]

    retiring = dict(session=INITIAL["session"], resource=SPACE.resource, generation=8)
    assert send("receive", 11, command=command()) == "received"
    assert send("advance", 12) == "started"
    assert send("receive", 13, command=command(43)) == "received"
    assert send("retire", 14, **retiring) == "draining"
    assert send("receive", 15, command=command(44)) == "stale_generation"
    assert send("receive", 16, command=command(45, generation=8)) == "draining"
    assert send("advance", 32) == "completed"
    assert send("retire", 33, **retiring) == "retired"
    assert send("advance", 34) == "idle"
    assert workers({"op": "inspect"})["starts"] == [command()]


def test_one_session_with_monotonic_time_and_order(workers: Exchange) -> None:
    assert (
        workers(open_session("other", 7, SPACE, LIMITS))["event"] == "invalid_message"
    )
    assert (
        workers(dict(op="receive", now_ns=12 * MS, command=command()))["event"]
        == "received"
    )
    assert workers(dict(op="advance", now_ns=11 * MS))["event"] == "clock_regression"
    assert (
        workers(dict(op="receive", now_ns=13 * MS, command=command(41)))["event"]
        == "out_of_order"
    )
    assert workers(dict(op="advance", now_ns=14 * MS))["event"] == "started"


@pytest.mark.parametrize(
    "changes",
    [
        {"positions_rad": [-1.1, 0, 0]},
        {"positions_rad": [1]},
        {"space": "other"},
        {"hold_ns": 0},
        {"hold_ns": 20 * MS + 1},
    ],
)
def test_invalid_target_never_starts(workers: Exchange, changes: Message) -> None:
    result = workers(dict(op="receive", now_ns=15 * MS, command=command(**changes)))
    assert result["event"] == "invalid_target"
    assert workers(dict(op="advance", now_ns=16 * MS))["event"] == "idle"


def test_can_start_in_revocation_gap(workers: Exchange) -> None:
    cell = handoff(initial_cell(), SPACE.interface, Revoke("A", "B")).cell
    assert (
        workers(dict(op="receive", now_ns=22 * MS, command=command()))["event"]
        == "received"
    )
    assert workers(dict(op="advance", now_ns=23 * MS))["event"] == "started"
    request = dict(
        op="retire",
        now_ns=25 * MS,
        session=INITIAL["session"],
        resource=SPACE.resource,
        generation=8,
    )
    assert workers(request)["event"] == "draining"
    assert handoff(cell, SPACE.interface, RequestGrant("B")).outcome == "refused"
    assert workers(dict(op="advance", now_ns=43 * MS))["event"] == "completed"
    assert workers({**request, "now_ns": 43 * MS})["event"] == "retired"


def test_single_slot_and_future_start(workers: Exchange) -> None:
    assert (
        workers(dict(op="receive", now_ns=1, command=command(issued_ns=0)))["event"]
        == "received"
    )
    assert (
        workers(dict(op="receive", now_ns=2, command=command(43, issued_ns=0)))["event"]
        == "busy"
    )
    assert workers(dict(op="advance", now_ns=10 * MS - 1))["event"] == "idle"
    assert workers(dict(op="advance", now_ns=10 * MS))["event"] == "started"
    assert (
        workers(dict(op="receive", now_ns=10 * MS, command=command(43)))["event"]
        == "received"
    )
    assert workers(dict(op="advance", now_ns=30 * MS))["event"] == "completed"
    assert workers(dict(op="advance", now_ns=30 * MS))["event"] == "started"


def test_malformed_messages_do_not_change_time(workers: Exchange) -> None:
    for change in (
        {"id": False},
        {"expires_ns": 2**64},
        {"hold_ns": 1.5},
        {"extra": 1},
        {"owner": None},
    ):
        assert workers(
            dict(op="receive", now_ns=100 * MS, command={**command(), **change})
        ) == {"event": "invalid_message"}
    assert workers(dict(op="advance", now_ns=1))["event"] == "idle"


def test_dispatch_checks_time_and_ownership_period() -> None:
    cell = initial_cell()
    approved = authorize(
        cell,
        "A",
        ACTION,
        SPACE,
        LIMITS,
        command_id=42,
        now_ns=10 * MS,
        expires_ns=100 * MS,
    )
    assert isinstance(approved, AuthorizedCommand)
    new_cell = Cell(cell.resources, {SPACE.resource: Owned("A", 9)})
    assert dispatch_check(new_cell, approved, SPACE, 11 * MS, LIMITS) == "revoked"
    assert dispatch_check(cell, approved, SPACE, 10 * MS - 1, LIMITS) == "too_early"
    assert (
        dispatch_check(cell, approved, SPACE, 80 * MS + 1, LIMITS)
        == "insufficient_time"
    )
    assert dispatch_check(cell, approved, SPACE, 2**64, LIMITS) == "invalid_command"


def test_execution_evidence_survives_out_of_order_reports() -> None:
    evidence = Evidence()
    evidence.observe({"id": 42, "event": "received"})
    evidence.observe({"id": 42, "event": "duplicate"})
    assert evidence.execution(42) == "unknown"
    evidence.observe({"id": 42, "event": "completed"})
    evidence.observe({"id": 42, "event": "started"})
    assert evidence.execution(42) == "completed"
    assert evidence.execution(43) == "unknown"


@given(hold=st.integers(1, 20 * MS), remaining=st.integers(0, 20 * MS))
def test_whole_hold_must_fit(hold: int, remaining: int) -> None:
    target = JointTarget(SPACE, ACTION.positions_rad, hold)
    expiry = 2**64 - 1
    result = authorize(
        initial_cell(),
        "A",
        target,
        SPACE,
        LIMITS,
        command_id=42,
        now_ns=expiry - remaining,
        expires_ns=expiry,
    )
    if remaining >= hold:
        assert isinstance(result, AuthorizedCommand)
    else:
        assert result == ("expired" if remaining == 0 else "insufficient_time")


def test_command_requires_named_fields(workers: Exchange) -> None:
    positional = [
        42,
        INITIAL["session"],
        SPACE.resource,
        "A",
        7,
        SPACE.id,
        list(ACTION.positions_rad),
        ACTION.hold_ns,
        10 * MS,
        10 * MS,
        100 * MS,
    ]
    assert workers(dict(op="receive", now_ns=15 * MS, command=positional)) == {
        "event": "invalid_message"
    }
    assert workers(dict(op="advance", now_ns=16 * MS))["event"] == "idle"
