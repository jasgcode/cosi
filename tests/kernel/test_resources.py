import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.kernel.resources import (
    Cell,
    Interface,
    ResourceDecision,
    ResourceMap,
    check_access,
    confirm_retirement,
    handoff,
)
from cosi.kernel.step import Owned, RequestGrant, Revoke

FIXTURE = Path(__file__).parents[1] / "fixtures" / "resources.json"
RESOURCES = json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def cell() -> Cell:
    initial = RESOURCES["initial"]
    resources = ResourceMap(
        session=initial["session"],
        interfaces=tuple(Interface(**row) for row in initial["interfaces"]),
        readers={name: frozenset(ids) for name, ids in initial["readers"].items()},
    )
    return Cell(
        resources,
        {name: Owned(**row) for name, row in initial["ownership"].items()},
    )


def apply_event(cell: Cell, event: dict[str, Any]) -> ResourceDecision:
    match event["type"]:
        case "control" | "observe":
            return check_access(cell, event["interface"], event["actor"], event["type"])
        case "revoke":
            revoke = Revoke(event["owner"], event["successor"])
            return handoff(cell, event["interface"], revoke)
        case "request_grant":
            return handoff(cell, event["interface"], RequestGrant(event["candidate"]))
        case "retirement_confirmed":
            return confirm_retirement(
                cell, event["session"], event["resource"], event["installed_generation"]
            )
        case _:
            raise ValueError(f"Unknown event {event!r}")


@pytest.mark.parametrize(
    "steps", [pytest.param(c["steps"], id=c["id"]) for c in RESOURCES["cases"]]
)
def test_resources(cell: Cell, steps: list[dict[str, Any]]) -> None:
    for index, item in enumerate(steps, start=1):
        before = dict(cell.ownership)
        result = apply_event(cell, item["event"])
        assert result.outcome == item["expect_outcome"], f"step {index}"
        assert result.resource == item["expect_resource"], f"step {index}"
        assert cell.ownership == before
        for resource, state in before.items():
            if resource != result.resource:
                assert result.cell.ownership[resource] == state
        cell = result.cell


def test_configuration_rejects_ambiguous_or_dangling_bindings() -> None:
    joint = Interface("joint", "arm", "control")
    with pytest.raises(ValueError, match="Duplicate"):
        ResourceMap("trial", (joint, Interface("joint", "gripper", "control")), {})
    with pytest.raises(ValueError, match="observation"):
        ResourceMap("trial", (joint,), {"camera": frozenset({"C"})})
    with pytest.raises(ValueError, match="ownership"):
        Cell(ResourceMap("trial", (joint,), {}), {})


def test_configuration_and_ownership_are_snapshots() -> None:
    video = Interface("rgb", "camera", "observe")
    joint = Interface("joint", "arm", "control")
    readers = {"camera": frozenset({"C"})}
    owners = {"arm": Owned("A", 7)}
    cell = Cell(ResourceMap("trial", (video, joint), readers), owners)
    readers.clear()
    owners.clear()
    assert check_access(cell, "rgb", "C", "observe").outcome == "allowed"
    assert check_access(cell, "joint", "A", "control").outcome == "allowed"


def test_handoff_requires_a_control_interface(cell: Cell) -> None:
    assert handoff(cell, "wrist_rgb", RequestGrant("C")).outcome == "wrong_mode"
    assert handoff(cell, "camera", Revoke("A", "B")).outcome == "unknown_interface"


def test_wrong_session_or_unknown_resource_cannot_confirm(cell: Cell) -> None:
    pending = handoff(cell, "joint_position", Revoke("A", "B")).cell
    old = confirm_retirement(pending, "old", "arm", 8)
    assert old.outcome == "wrong_session"
    assert old.cell == pending
    unknown = confirm_retirement(pending, "trial-1", "missing", 8)
    assert unknown.outcome == "unknown_resource"
    assert unknown.cell == pending
    assert handoff(pending, "cartesian_pose", RequestGrant("B")).outcome == "refused"


@given(generation=st.integers(min_value=1), first=st.sampled_from(["left", "right"]))
def test_confirmation_only_unlocks_its_target(generation: int, first: str) -> None:
    arms = ("left", "right")
    interfaces = tuple(Interface(f"{arm}.joint", arm, "control") for arm in arms)
    resources = ResourceMap("trial", interfaces, {})
    cell = Cell(resources, {arm: Owned("A", generation) for arm in arms})
    for arm in arms:
        cell = handoff(cell, f"{arm}.joint", Revoke("A", "B")).cell

    confirmed = confirm_retirement(cell, "trial", first, generation + 1)
    for arm in arms:
        grant = handoff(confirmed.cell, f"{arm}.joint", RequestGrant("B"))
        if arm == first:
            assert grant.outcome == "granted"
            assert grant.cell.ownership[arm] == Owned("B", generation + 1)
        else:
            assert grant.outcome == "refused"
            assert grant.cell == confirmed.cell
