from dataclasses import replace
from pathlib import Path

import pytest

from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.observations import Frame, Job, Proposal, Snapshot, prepare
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
    path = tmp_path / "roundtrip.sqlite"
    with Journal(path, build="test", clock_domain="scripted") as journal:
        supervisor = Supervisor(CELL, SPACE, LIMITS, journal=journal, clock=lambda: 25)
        old = proposal(supervisor.cell)
        for owner, successor in [("A", "B"), ("B", "A")]:
            assert supervisor.revoke(owner, successor=successor) == "revoked"
            report = {**supervisor.retirement_request(), "event": "retired"}
            assert supervisor.observe(report) == "confirmed"
            assert (
                supervisor.client(successor).request_control("g").outcome == "granted"
            )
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
