import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.execution.controller import Controller, Options
from cosi.execution.pack import Config, Message
from cosi.execution.protocol import open_session
from cosi.kernel.authorization import ExecutionLimits
from cosi_experiments.shared import SPACE


def bound(timeout: int = 0) -> Controller:
    config = open_session(
        "load", 7, SPACE, ExecutionLimits(20, 100, 1), watchdog_timeout_ns=timeout
    )
    del config["op"]
    config["limits_rad"] = [list(pair) for pair in SPACE.limits_rad]
    device = Controller(Config(**config), Options())
    assert device.handle(dict(op="bind", config=config), 0)["event"] == "bound"
    return device


def start(key: int = 42) -> Message:
    return dict(
        op="start",
        command=dict(
            id=key,
            session="load",
            generation=7,
            resource="arm",
            owner="A",
            space=SPACE.id,
            positions_rad=[0, 0, 0],
            issued_ns=0,
            not_before_ns=0,
            hold_ns=19,
            expires_ns=100,
        ),
    )


@given(delay=st.integers(0, 110), jitter=st.integers(0, 9))
def test_controller_uses_original_deadline_and_observed_end(
    delay: int, jitter: int
) -> None:
    device = bound()
    result = device.handle(start(), delay)
    if delay > 80:
        assert result["event"] in (
            "insufficient_time",
            "insufficient_reserve",
            "expired",
        )
        assert not device.pack.starts
        return
    assert result == dict(event="started", at_ns=delay, id=42)
    device.advance(delay + 19 + jitter)
    terminal = device.handle(dict(op="poll", id=42), 150)
    assert terminal["at_ns"] == delay + 19 + jitter
    assert terminal["event"] == ("overrun" if jitter > 1 else "completed")
    assert terminal.get("overrun_ns", 0) == max(0, jitter - 1)


@pytest.mark.parametrize("deadline", [None, False, 9, 10])
def test_controller_requires_fresh_start_permission(deadline: int | None) -> None:
    device = bound(6)
    assert (
        device.handle({**start(), "start_before_ns": deadline}, 10)["event"]
        == "supervision_elapsed"
    )
    assert not device.pack.starts


def test_controller_never_queues_a_second_command() -> None:
    device = bound()
    assert device.handle(start(), 0)["event"] == "started"
    assert device.handle(start(43), 1)["event"] == "busy"
    device.advance(19)
    assert device.pack.pending is None
    assert [cmd.id for cmd in device.pack.starts] == [42]


def test_binding_cannot_relax_execution_limits() -> None:
    config = open_session("load", 7, SPACE, ExecutionLimits(20, 100, 1))
    del config["op"]
    config["limits_rad"] = [list(pair) for pair in SPACE.limits_rad]
    device = Controller(Config(**config), Options())
    config["execution_reserve_ns"] = 0
    assert (
        device.handle(dict(op="bind", config=config), 0)["event"]
        == "unsupported_controller"
    )
    assert device.handle(start(), 1)["event"] == "unbound"
