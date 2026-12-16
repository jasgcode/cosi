from pathlib import Path

import pytest

from cosi.execution.client import executor
from cosi.execution.protocol import encode, open_session
from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import (
    AuthorizedCommand,
    ExecutionLimits,
    authorize,
    dispatch_check,
)
from cosi_experiments.shared import CELL, MS, SPACE


@pytest.mark.parametrize("rust", [False, True])
def test_reserve_applies_at_receipt_and_start(binary: Path, rust: bool) -> None:
    base = ExecutionLimits(5 * MS, 8 * MS)
    approved = authorize(
        CELL,
        "A",
        JointTarget(SPACE, (0, 0, 0), 4 * MS),
        SPACE,
        base,
        command_id=42,
        now_ns=0,
        expires_ns=8 * MS,
    )
    assert isinstance(approved, AuthorizedCommand)
    cmd = encode(approved)
    with executor(binary if rust else None) as send:
        setup = open_session("load", 7, SPACE, base)
        for reserve in (-1, False, 5 * MS, 2**64):
            assert send({**setup, "execution_reserve_ns": reserve}) == {
                "event": "invalid_message"
            }
        assert send({**setup, "execution_reserve_ns": MS}) == {"event": "opened"}
        assert (
            send(dict(op="receive", command={**cmd, "hold_ns": 4 * MS + 1}, now_ns=0))[
                "event"
            ]
            == "insufficient_reserve"
        )
        assert send(dict(op="receive", command=cmd, now_ns=0))["event"] == "received"
        assert (
            send(dict(op="advance", now_ns=3 * MS + 1))["event"]
            == "insufficient_reserve"
        )
        assert (
            send(dict(op="receive", command={**cmd, "id": 43}, now_ns=3 * MS + 1))[
                "event"
            ]
            == "insufficient_reserve"
        )
        assert send({"op": "inspect"})["starts"] == []


@pytest.mark.parametrize("rust", [False, True])
@pytest.mark.parametrize("excess,outcome", [(0, "completed"), (1, "overrun")])
def test_reserve_keeps_original_cutoff(
    binary: Path, rust: bool, excess: int, outcome: str
) -> None:
    limits = ExecutionLimits(5 * MS, 8 * MS, MS)
    target = JointTarget(SPACE, (0, 0, 0), 4 * MS)
    approved = authorize(
        CELL, "A", target, SPACE, limits, command_id=42, now_ns=0, expires_ns=8 * MS
    )
    assert isinstance(approved, AuthorizedCommand)
    assert (
        dispatch_check(CELL, approved, SPACE, 3 * MS + 1, limits)
        == "insufficient_reserve"
    )
    assert dispatch_check(CELL, approved, SPACE, 3 * MS, limits) == "ready"
    with executor(binary if rust else None) as send:
        assert send(open_session("load", 7, SPACE, limits)) == {"event": "opened"}
        assert (
            send(dict(op="receive", command=encode(approved), now_ns=3 * MS))["event"]
            == "received"
        )
        assert send(dict(op="advance", now_ns=3 * MS))["event"] == "started"
        assert send(dict(op="advance", now_ns=8 * MS + excess))["event"] == outcome
        assert send({"op": "inspect"})["starts"] == [encode(approved)]


def test_reserve_does_not_truncate_a_full_hold() -> None:
    limits = ExecutionLimits(5 * MS, 8 * MS, MS)
    assert (
        authorize(
            CELL,
            "A",
            JointTarget(SPACE, (0, 0, 0), 5 * MS),
            SPACE,
            limits,
            command_id=42,
            now_ns=0,
            expires_ns=8 * MS,
        )
        == "insufficient_reserve"
    )
    assert limits.check(0, 0, 8 * MS, 4 * MS, 4 * MS + 1) == "insufficient_time"
    with pytest.raises(ValueError):
        ExecutionLimits(5 * MS, 8 * MS, 5 * MS)


def test_reserve_near_clock_limit() -> None:
    end = 2**64 - 1
    limits = ExecutionLimits(end, end, end - 1)
    assert limits.check(0, 0, end, 1, 0) is None
    assert limits.check(0, 0, end, 2, 0) == "insufficient_reserve"


def test_reserve_refusals_count_as_missed_work() -> None:
    from cosi.execution.client import Message
    from cosi_experiments.stress import measure

    def inspect_only(request: Message) -> Message:
        assert request == {"op": "inspect"}
        return {"starts": [], "events": [], "peak_outstanding_ns": 0}

    report = measure(inspect_only, 1000, 10, 0, 1, ExecutionLimits(5 * MS, 8 * MS, MS))
    assert report["starts"] == report["late_completions"] == 0
    assert sum(report["outcomes"].values()) == report["attempts"] == 10
