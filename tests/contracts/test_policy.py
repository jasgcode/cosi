from dataclasses import replace
from pathlib import Path

import pytest

from cosi.execution.streaming import ObservationBuffer
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.observations import (
    Frame,
    Job,
    Proposal,
    Requirements,
    Snapshot,
    prepare,
)
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import Journal, Supervisor, read_journal
from cosi.supervisor.replay import replay

SPACE = JointSpace("arm.v1", "joint", "arm", ("elbow",), ((-1, 1),), 10)
LIMITS = ExecutionLimits(10, 100)
RESOURCES = ResourceMap(
    "trial",
    (Interface("joint", "arm", "control"), Interface("rgb", "camera", "observe")),
    {"camera": frozenset({"A", "B"})},
)
CELL = Cell(RESOURCES, {"arm": Owned("A", 7)})
TARGET = JointTarget(SPACE, (0.25,), 5)


def proposal(cell: Cell, *, fresh_until: int = 60) -> Proposal:
    snap = Snapshot(3, "trial", "A", 10, (Frame("rgb", 1, 5, 6, 0.2),), fresh_until)
    job = prepare(cell, snap, SPACE, 500)
    assert isinstance(job, Job)
    return Proposal(job, 11, 20, TARGET)


def test_prior_policy_result_cannot_follow_owner_back(tmp_path: Path) -> None:
    cell = replace(CELL, observation_requirements=Requirements(("rgb",), 55, 0))
    path = tmp_path / "roundtrip.sqlite"
    with Journal(path, build="test", clock_domain="scripted") as journal:
        supervisor = Supervisor(cell, SPACE, LIMITS, journal=journal, clock=lambda: 25)
        old = proposal(supervisor.cell)
        for owner, successor in [("A", "B"), ("B", "A")]:
            assert supervisor.revoke(owner, successor=successor) == "revoked"
            report = {**supervisor.retirement_request(), "event": "retired"}
            assert supervisor.observe(report) == "confirmed"
            assert (
                supervisor.client(successor).request_control("g").outcome == "granted"
            )
        assert supervisor.cell.observation_requirements == cell.observation_requirements
        a = supervisor.client("A")
        assert a.submit_proposal("old", old).outcome == "stale_generation"
        fresh = proposal(supervisor.cell)
        assert a.submit_proposal("new", fresh).command_id == 1
        assert a.submit_proposal("new", fresh).retry
        assert a.submit_proposal("new", old).outcome == "conflict"
        release = supervisor.dispatch(1).message
        assert release is not None
        assert release["command"]["generation"] == 9
        assert release["command"]["expires_ns"] == 60
    history = read_journal(path)
    assert replay(history).checked == len(history.events)
    assert history.status("A", "old").outcome == "stale_generation"
    assert history.events[6]["input"]["job"]["generation"] == 7
    assert history.events[7]["input"]["job"]["snapshot"]["frames"][0]["sequence"] == 1


def test_policy_context_and_expiry() -> None:
    now = 25
    supervisor = Supervisor(CELL, SPACE, LIMITS, clock=lambda: now)
    p = proposal(CELL)
    client = supervisor.client("A")
    assert supervisor.client("B").submit_proposal("other", p).outcome == "refused"
    assert (
        client.submit_proposal(
            "wrong", replace(p, job=replace(p.job, space=replace(SPACE, id="other")))
        ).outcome
        == "space_mismatch"
    )
    assert (
        client.submit_proposal("stale", proposal(CELL, fresh_until=now)).outcome
        == "stale"
    )
    assert client.submit_proposal("p", p).command_id == 1
    now = 60
    assert supervisor.dispatch(1).outcome == "expired"
    assert client.submit("direct", TARGET, expires_ns=95).command_id == 2


def test_last_generation_withdraws_without_wraparound() -> None:
    last = 2**64 - 1
    cell = Cell(RESOURCES, {"arm": Owned("A", last)})
    supervisor = Supervisor(cell, SPACE, LIMITS, clock=lambda: 25)
    assert supervisor.client("A").submit("a", TARGET, expires_ns=90).command_id == 1
    assert supervisor.revoke("A", successor="B") == "generation_exhausted"
    assert supervisor.dispatch(1).outcome == "revoked"
    with pytest.raises(ValueError, match="No pending"):
        supervisor.retirement_request()
    supervisor.observe(
        dict(event="retired", session="trial", resource="arm", generation=last)
    )
    assert supervisor.client("B").request_control("g").outcome == "refused"


@pytest.mark.parametrize(
    ("frames", "reason"),
    [
        ((), "missing"),
        (
            (Frame("rgb", 2, 5, 6, 0.2), Frame("rgb", 1, 7, 8, 0.3)),
            "out_of_order",
        ),
        ((Frame("rgb", 1, 5, 6, float("nan")),), "invalid_frame"),
        ((Frame("rgb", 1, 11, 11, 0.2),), "future_observation"),
        ((Frame("rgb", 1, 5, 11, 0.2),), "future_observation"),
        ((Frame("rgb", 1, 6, 5, 0.2),), "future_capture"),
        (
            (Frame("rgb", 1, 5, 6, 0.2), Frame("rgb", 2, 7, 8, 0.3, "device")),
            "wrong_clock",
        ),
        ((Frame("rgb", -1, 5, 6, 0.2),), "invalid_frame"),
    ],
)
def test_invalid_snapshot_never_reaches_dispatch(
    frames: tuple[Frame, ...], reason: str, tmp_path: Path
) -> None:
    path = tmp_path / "refusal.sqlite"
    with Journal(path, build="test", clock_domain="scripted") as journal:
        supervisor = Supervisor(CELL, SPACE, LIMITS, journal=journal, clock=lambda: 25)
        client = supervisor.client("A")
        valid = proposal(CELL)
        snapshot = replace(valid.job.snapshot, frames=frames)
        prepared = prepare(CELL, snapshot, SPACE, valid.job.id)
        changed = replace(valid, job=replace(valid.job, snapshot=snapshot))
        reply = client.submit_proposal("changed", changed)
        dispatch = supervisor.dispatch(1)
        assert prepared == reason
        assert reply.outcome == reason and reply.command_id is None
        assert dispatch.outcome == "unknown_command"
        assert dispatch.message is None
        assert client.submit_proposal("valid", valid).command_id == 1
    history = read_journal(path)
    assert replay(history).checked == len(history.events)


def test_snapshot_cannot_extend_selection_deadline(tmp_path: Path) -> None:
    requirements = Requirements(("rgb",), max_age_ns=55, max_skew_ns=0)
    buffer = ObservationBuffer(RESOURCES, capacity=1)
    assert buffer.publish(Frame("rgb", 1, 5, 10, 0.2)) == "accepted"
    selected = buffer.select("A", requirements, 10)
    assert isinstance(selected, Snapshot) and selected.fresh_until_ns == 60
    cell = replace(CELL, observation_requirements=requirements)
    path = tmp_path / "freshness.sqlite"
    with Journal(path, build="test", clock_domain="scripted") as journal:
        supervisor = Supervisor(cell, SPACE, LIMITS, journal=journal, clock=lambda: 25)
        client = supervisor.client("A")
        job = prepare(supervisor.cell, selected, SPACE, 500)
        assert isinstance(job, Job)
        extended = replace(selected, fresh_until_ns=61)
        changed = Proposal(replace(job, snapshot=extended), 11, 20, TARGET)
        assert client.submit_proposal("late", changed).outcome == "invalid_freshness"
        assert prepare(supervisor.cell, extended, SPACE, 500) == "invalid_freshness"
        valid = Proposal(job, 11, 20, TARGET)
        assert client.submit_proposal("original", valid).command_id == 1
        release = supervisor.dispatch(1).message
        assert release is not None and release["command"]["expires_ns"] == 60
    history = read_journal(path)
    assert replay(history).checked == len(history.events)


def test_history_uses_latest_capture_of_each_required_stream() -> None:
    resources = ResourceMap(
        "trial",
        (*RESOURCES.by_name.values(), Interface("depth", "camera", "observe")),
        RESOURCES.readers,
    )
    req = Requirements(("rgb", "depth"), 30, 2, history=2, max_gap_ns=25)
    cell = Cell(resources, CELL.ownership, observation_requirements=req)
    rgb = (Frame("rgb", 1, 0, 1, 0.1), Frame("rgb", 2, 25, 26, 0.2))
    depth = (Frame("depth", 7, 1, 2, 0.3), Frame("depth", 8, 23, 24, 0.4))
    snap = Snapshot(1, "trial", "A", 35, rgb + depth, 53)
    assert isinstance(prepare(cell, snap, SPACE, 1), Job)
    assert (
        prepare(cell, replace(snap, fresh_until_ns=54), SPACE, 1) == "invalid_freshness"
    )
    assert prepare(cell, replace(snap, frames=rgb), SPACE, 1) == "missing"
    assert prepare(cell, replace(snap, frames=rgb + depth[1:]), SPACE, 1) == "missing"
    skewed = rgb + (depth[0], replace(depth[1], captured_ns=22))
    assert prepare(cell, replace(snap, frames=skewed), SPACE, 1) == "skew"
    gap = (rgb[0], replace(rgb[1], captured_ns=26)) + depth
    assert prepare(cell, replace(snap, frames=gap), SPACE, 1) == "gap"
