from dataclasses import replace
from pathlib import Path
from time import monotonic_ns, sleep

import pytest

from cosi.execution.client import Message
from cosi.execution.protocol import Evidence, heartbeat, open_session
from cosi.execution.simulation import freeze, simulation
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import confirm_retirement, handoff
from cosi.kernel.step import RequestGrant, Revoke
from cosi_experiments.shared import CELL, MS, SPACE

SPACE_WIDE = replace(SPACE, max_hold_ns=120 * MS)
SESSION = open_session(
    "load",
    7,
    SPACE_WIDE,
    ExecutionLimits(120 * MS, 500 * MS, MS),
    preempt_latency_ns=MS,
)
RETIRE = dict(op="retire", session="load", resource="arm", generation=8)
CANCEL = dict(op="cancel", session="load", resource="arm", generation=7, id=42)


@pytest.fixture(params=[False, True], ids=["per_request", "persistent"])
def transport(request: pytest.FixtureRequest) -> bool:
    return request.param


@pytest.fixture(params=["python", "rust"])
def engine(request: pytest.FixtureRequest, binary: Path) -> Path | None:
    return binary if request.param == "rust" else None


def target(key: int = 42, hold: int = 30, window: int = 500) -> Message:
    t = monotonic_ns()
    return dict(
        id=key,
        session="load",
        generation=7,
        resource="arm",
        owner="A",
        space=SPACE.id,
        positions_rad=[0, 0, 0],
        issued_ns=t,
        not_before_ns=t,
        hold_ns=hold * MS,
        expires_ns=t + window * MS,
    )


def test_normal_delivery(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        cmd = target()
        assert rig.submit(cmd)["event"] == "received"
        sleep(0.08)
        history = rig.observe()
        assert history["starts"] == [cmd]
        assert [e["event"] for e in history["events"]] == ["started", "completed"]
        assert rig.events()[-1]["occurred_at_ns"] == history["events"][-1]["at_ns"]


@pytest.mark.parametrize(
    ("window", "expected"),
    [(55, "expired"), (95, "insufficient_time")],
    ids=["expired_in_transit", "delivery_consumes_budget"],
)
def test_recheck_at_controller(
    engine: Path | None, transport: bool, window: int, expected: str
) -> None:
    with simulation(engine, SESSION, persistent=transport, delivery_ms=75) as rig:
        assert rig.submit(target(hold=30, window=window))["event"] == "received"
        sleep(0.11)
        assert rig.events()[-1]["event"] == expected
        assert rig.observe()["starts"] == []


def test_duplicate_at_both_boundaries(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        cmd = target()
        rig.submit(cmd)
        assert rig.submit(cmd)["event"] == "duplicate"
        assert rig.device(dict(op="start", command=cmd))["event"] == "duplicate"
        assert rig.observe()["starts"] == [cmd]


def test_freeze_before_delivery(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        assert rig.submit(target(window=80), delay_ns=35 * MS)["event"] == "received"
        with freeze(rig.executor):
            sleep(0.14)
            assert rig.observe()["starts"] == []
        assert rig.events()[-1]["event"] == "expired"
        assert rig.observe()["starts"] == []


def test_end_during_freeze(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        rig.submit(target(hold=60))
        assert rig.events()[0]["event"] == "started"
        with freeze(rig.executor):
            stopped = monotonic_ns()
            sleep(0.15)
            before = monotonic_ns()
            end = rig.observe()["events"][-1]
            assert end["event"] == "completed"
            assert stopped < end["at_ns"] < before
        assert rig.events()[-1]["event"] == "completed"


def test_successor_stays_upstream(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        cmd = target(hold=60)
        rig.submit(cmd)
        assert rig.submit(target(43, 10, 85))["event"] == "received"
        with freeze(rig.executor):
            sleep(0.13)
            assert rig.observe()["starts"] == [cmd]
        assert rig.events()[-1]["event"] == "expired"
        assert rig.observe()["starts"] == [cmd]


def test_executor_exit_does_not_stop_clock(
    engine: Path | None, transport: bool
) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        rig.submit(target(hold=60))
        assert rig.events()[0]["event"] == "started"
        rig.kill_executor()
        sleep(0.12)
        before = monotonic_ns()
        end = rig.observe()["events"][-1]
        assert end["event"] == "completed" and end["at_ns"] < before


def test_resume_after_supervision_expiry(engine: Path | None, transport: bool) -> None:
    with simulation(
        engine, {**SESSION, "watchdog_timeout_ns": 50 * MS}, persistent=transport
    ) as rig:
        assert (
            rig.send(heartbeat("load", "arm", 7, 1, monotonic_ns()))["event"]
            == "heartbeat"
        )
        rig.submit(target(hold=80))
        rig.submit(target(43))
        with freeze(rig.executor):
            sleep(0.14)
        assert (
            rig.send(heartbeat("load", "arm", 7, 2, monotonic_ns()))["event"]
            == "watchdog_expired"
        )
        assert rig.send(RETIRE)["event"] == "watchdog_expired"
        assert [cmd["id"] for cmd in rig.observe()["starts"]] == [42]


def test_lost_stop_preserves_original_bound(
    engine: Path | None, transport: bool
) -> None:
    with simulation(engine, SESSION, persistent=transport, lose_cancel=True) as rig:
        rig.submit(target(hold=60))
        assert rig.send(CANCEL)["event"] == "cancelling"
        sleep(0.12)
        start, end = rig.observe()["events"]
        assert end["event"] == "completed" and end["at_ns"] >= start["at_ns"] + 60 * MS
        assert rig.events()[-1]["event"] == "completed"


def test_delayed_evidence(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport, report_ms=40) as rig:
        rig.submit(target())
        sleep(0.12)
        end = rig.events()[-1]
        assert end["event"] == "completed"
        assert end["observed_at_ns"] - end["occurred_at_ns"] >= 40 * MS


def test_missing_evidence_blocks_transfer(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport, lose_report=True) as rig:
        rig.submit(target())
        rig.submit(target(43))
        sleep(0.1)
        assert rig.observe()["events"][-1]["event"] == "completed"
        evidence = Evidence()
        for event in rig.events():
            evidence.observe(event)
        assert evidence.execution(42) == "unknown"
        assert rig.send(RETIRE)["event"] == "controller_unknown"
        assert len(rig.observe()["starts"]) == 1


def test_controller_fences_old_generation(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        assert rig.send(RETIRE)["event"] == "retired"
        assert (
            rig.device(dict(op="start", command=target()))["event"]
            == "stale_generation"
        )
        assert rig.observe()["starts"] == []


def test_missing_capability_refuses_session(
    engine: Path | None, transport: bool
) -> None:
    with simulation(
        engine, SESSION, persistent=transport, independent_timeout=False
    ) as rig:
        assert rig.opened == {"event": "unsupported_controller"}
        assert rig.observe()["starts"] == []


def test_controller_itself_wakes_late(engine: Path | None, transport: bool) -> None:
    with simulation(engine, SESSION, persistent=transport) as rig:
        rig.submit(target(hold=60))
        assert rig.events()[0]["event"] == "started"
        with freeze(rig.controller):
            sleep(0.16)
        start, end = rig.observe()["events"]
        assert end["event"] == "overrun"
        assert end["overrun_ns"] == end["at_ns"] - start["at_ns"] - 120 * MS
        assert rig.events()[-1]["event"] == "overrun"


def test_frozen_handoff_needs_report(engine: Path | None, transport: bool) -> None:
    with simulation(
        engine, {**SESSION, "preempt_latency_ns": 0}, persistent=transport
    ) as rig:
        rig.submit(target(hold=60))
        assert rig.send(RETIRE)["event"] == "draining"
        transfer = handoff(CELL, SPACE.interface, Revoke("A", "B")).cell
        with freeze(rig.executor):
            sleep(0.13)
            assert rig.observe()["events"][-1]["event"] == "completed"
            assert (
                handoff(transfer, SPACE.interface, RequestGrant("B")).outcome
                != "granted"
            )
        report = rig.send(RETIRE)
        assert report["event"] == "retired"
        assert rig.events()[-1]["event"] == "completed"
        confirmed = confirm_retirement(
            transfer, report["session"], report["resource"], report["generation"]
        )
        assert (
            handoff(confirmed.cell, SPACE.interface, RequestGrant("B")).outcome
            == "granted"
        )
