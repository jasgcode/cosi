import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.execution.client import Message, executor
from cosi.execution.protocol import Evidence, open_session
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import (
    AuthorizedCommand,
    ExecutionLimits,
    authorize,
    dispatch_check,
)
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
DATA = json.loads((FIXTURES / "bounds.json").read_text())
SPACE = JointSpace(**json.loads((FIXTURES / "actions.json").read_text())["space"])


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda case: case["id"])
@pytest.mark.parametrize("engine", ["python", "rust"])
def test_bounded_execution(binary: Path, engine: str, case: Message) -> None:
    with executor(binary if engine == "rust" else None) as send:
        assert send(
            open_session("trial", 7, SPACE, ExecutionLimits(**DATA["limits"]))
        ) == {"event": "opened"}
        for now, op, changes, expected in case["steps"]:
            message: Message = {"op": op, "now_ns": now}
            if op == "receive":
                message["command"] = {**DATA["command"], **changes}
            reply = send(message)
            assert reply["event"] == expected
            assert reply["at_ns"] == now
            if expected == "overrun":
                assert reply["overrun_ns"] == case["overrun_ns"]
        log = send({"op": "inspect"})
        assert [cmd["id"] for cmd in log["starts"]] == case["starts"]
        assert log["peak_outstanding_ns"] == case["peak_ns"]
        assert log["outstanding_ns"] == 0


def test_approval_and_dispatch_use_the_same_absolute_bound() -> None:
    resource = ResourceMap("trial", (Interface(SPACE.interface, "arm", "control"),), {})
    cell = Cell(resource, {"arm": Owned("A", 7)})
    limits = ExecutionLimits(**DATA["limits"])
    action = JointTarget(SPACE, (0, 0, 0), limits.max_hold_ns)

    def approve(policy: ExecutionLimits) -> AuthorizedCommand | str:
        return authorize(
            cell,
            "A",
            action,
            SPACE,
            policy,
            command_id=42,
            now_ns=0,
            expires_ns=9000000,
        )

    assert approve(limits) == "horizon_exceeded"
    broad = ExecutionLimits(5000000, 9000000)
    command = approve(broad)
    assert isinstance(command, AuthorizedCommand)
    assert dispatch_check(cell, command, SPACE, 2000000, limits) == "horizon_exceeded"
    assert dispatch_check(cell, command, SPACE, 2000000, broad) == "ready"
    assert approve(ExecutionLimits(4000000, 9000000)) == "invalid_target"


@pytest.mark.parametrize("hold,horizon", [(0, 8), (5, 4), (5, False), (1, 2**64)])
def test_invalid_limits(hold: int, horizon: int) -> None:
    with pytest.raises(ValueError):
        ExecutionLimits(hold, horizon)


@pytest.mark.parametrize("engine", ["python", "rust"])
def test_invalid_session_never_relaxes_bounds(binary: Path, engine: str) -> None:
    valid = open_session("trial", 7, SPACE, ExecutionLimits(**DATA["limits"]))
    with executor(binary if engine == "rust" else None) as send:
        for horizon in (None, 0, 4999999, False, 2**64):
            msg = valid.copy()
            if horizon is None:
                del msg["max_authorization_horizon_ns"]
            else:
                msg["max_authorization_horizon_ns"] = horizon
            assert send(msg) == {"event": "invalid_message"}
        assert send(valid) == {"event": "opened"}
        assert send({**valid, "max_authorization_horizon_ns": 1000000000}) == {
            "event": "invalid_message"
        }
        cmd = DATA["command"].copy()
        del cmd["issued_ns"]
        assert send(dict(op="receive", command=cmd, now_ns=0)) == {
            "event": "invalid_message"
        }
        assert (
            send(
                dict(
                    op="receive",
                    command={**DATA["command"], "expires_ns": 8000001},
                    now_ns=0,
                )
            )["event"]
            == "horizon_exceeded"
        )


@pytest.mark.parametrize("engine", ["python", "rust"])
def test_expiry_is_not_retirement_confirmation(binary: Path, engine: str) -> None:
    with executor(binary if engine == "rust" else None) as send:
        assert send(
            open_session("trial", 7, SPACE, ExecutionLimits(**DATA["limits"]))
        ) == {"event": "opened"}
        cmd = DATA["command"]
        assert send(dict(op="receive", command=cmd, now_ns=0))["event"] == "received"
        assert send(dict(op="advance", now_ns=1000000))["event"] == "started"
        assert send({"op": "inspect"})["outstanding_ns"] == 7000000
        retire = dict(op="retire", session="trial", resource="arm", generation=8)
        assert send(dict(**retire, now_ns=2000000))["event"] == "draining"
        assert send(dict(**retire, now_ns=9000000))["event"] == "draining"
        assert send({"op": "inspect"})["outstanding_ns"] == 0
        assert send(dict(op="advance", now_ns=9000000)) == dict(
            event="overrun", id=42, at_ns=9000000, overrun_ns=3000000
        )
        assert send(dict(**retire, now_ns=9000000))["event"] == "retired"


def test_overrun_is_terminal_evidence() -> None:

    evidence = Evidence()
    evidence.observe({"event": "overrun", "id": 42, "overrun_ns": 1})
    evidence.observe({"event": "started", "id": 42})
    assert evidence.execution(42) == "overrun"


@given(
    issued=st.integers(0, 2**64 - 1 - 8000001),
    delay=st.integers(0, 8000000),
    hold=st.integers(1, 5000000),
    extra=st.integers(0, 1),
)
def test_delay_never_extends_authorization(
    issued: int, delay: int, hold: int, extra: int
) -> None:
    limits = ExecutionLimits(**DATA["limits"])
    expiry = issued + limits.max_authorization_horizon_ns + extra
    result = limits.check(issued, issued, expiry, hold, issued + delay)
    if extra:
        assert result == "horizon_exceeded"
    else:
        assert (result is None) == (delay + hold <= limits.max_authorization_horizon_ns)
