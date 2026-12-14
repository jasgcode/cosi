import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.kernel.actions import ActionError, JointSpace, JointTarget, check_action
from cosi.kernel.codecs import (
    decode_native,
    decode_tensor,
    encode_native,
    encode_tensor,
)
from cosi.kernel.resources import Cell, Interface, ResourceMap, handoff
from cosi.kernel.step import Owned, Revoke

FIXTURE = Path(__file__).parents[1] / "fixtures" / "actions.json"
ACTIONS = json.loads(FIXTURE.read_text(encoding="utf-8"))
SPACE = JointSpace(**ACTIONS["space"])
DECODERS = {"tensor": decode_tensor, "native": decode_native}


@pytest.fixture
def cell() -> Cell:
    initial = ACTIONS["initial"]
    interface = Interface("joint_position", "arm", "control")
    resources = ResourceMap(initial["session"], (interface,), {})
    return Cell(resources, {"arm": Owned(initial["owner"], initial["generation"])})


def assert_access(case: dict[str, Any], cell: Cell) -> None:
    inputs = ACTIONS["inputs"]
    tensor = decode_tensor(inputs["tensor"], SPACE)
    native = decode_native(inputs["native"], SPACE)
    assert tensor.action == native.action
    assert tensor.original != native.original
    if "expect_positions_rad" in case:
        assert tensor.action.positions_rad == tuple(case["expect_positions_rad"])
        assert tensor.action.hold_ns == case["expect_hold_ns"]
    actor = case.get("actor", ACTIONS["initial"]["owner"])
    for decoded in (tensor, native):
        result = check_action(cell, actor, decoded.action, SPACE)
        assert result.resource == case["expect_resource"]
        assert result.outcome == case["expect_access"]


def assert_round_trip(action: JointTarget, via: list[str]) -> None:
    inputs = ACTIONS["inputs"]
    original = action
    for destination in via:
        if destination == "native":
            order = tuple(inputs["native"]["joint_names"])
            encoded = encode_native(action, joint_names=order)
        else:
            encoded = encode_tensor(action)
        assert encoded == inputs[destination]
        action = DECODERS[destination](encoded, SPACE).action
        assert action == original


@pytest.mark.parametrize("case", ACTIONS["cases"], ids=lambda case: case["id"])
def test_actions(case: dict[str, Any], cell: Cell) -> None:
    if "expect_access" in case:
        assert_access(case, cell)
        return

    source = case["input"]
    decode = DECODERS[source]
    payload = deepcopy(ACTIONS["inputs"][source])
    payload.update(case.get("replace", {}))
    if "omit" in case:
        del payload[case["omit"]]

    if "encode_joints" in case:
        action = decode(payload, SPACE).action
        with pytest.raises(ActionError, match=case["expect_error"]):
            encode_native(action, joint_names=tuple(case["encode_joints"]))
    elif "nonfinite_values" in case:
        for value in case["nonfinite_values"]:
            payload["values"][0][0] = float(value)
            with pytest.raises(ActionError, match=case["expect_error"]):
                decode(payload, SPACE)
    elif "expect_error" in case:
        with pytest.raises(ActionError, match=case["expect_error"]):
            decode(payload, SPACE)
    elif "via" in case:
        assert_round_trip(decode(payload, SPACE).action, case["via"])
    else:
        decoded = decode(payload, SPACE)
        expected = tuple(case["expect_positions_rad"])
        if "mutate_first_value_to" in case:
            payload["values"][0][0] = case["mutate_first_value_to"]
            assert decoded.original["values"] == (expected,)
        assert decoded.action.positions_rad == expected


@pytest.mark.parametrize("source", ["tensor", "native"])
@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("unit", "deg", "unsupported_unit"),
        ("hold_ns", 0, "invalid_hold"),
        ("hold_ns", True, "invalid_hold"),
        ("hold_ns", 20_000_001, "invalid_hold"),
        ("resource", "camera", "unsupported_fields"),
    ],
)
def test_invalid_context(source: str, field: str, value: object, error: str) -> None:
    payload = {**ACTIONS["inputs"][source], field: value}
    with pytest.raises(ActionError, match=error):
        DECODERS[source](payload, SPACE)


@pytest.mark.parametrize(
    ("source", "changes", "error"),
    [
        ("tensor", {"values": [0.1, 0.2, 0.3]}, "wrong_dimension"),
        ("tensor", {"values": [[0, 0, 0], [0, 0, 0]]}, "wrong_dimension"),
        ("tensor", {"values": [[True, 0, 0]]}, "invalid_number"),
        ("native", {"positions": [0, 0]}, "wrong_dimension"),
        ("native", {"positions": [0, 0, float("inf")]}, "nonfinite_target"),
        ("native", {"joint_names": ["shoulder", "elbow", "finger"]}, "unknown_joint"),
    ],
)
def test_invalid_sample(source: str, changes: dict[str, object], error: str) -> None:
    payload = {**ACTIONS["inputs"][source], **changes}
    with pytest.raises(ActionError, match=error):
        DECODERS[source](payload, SPACE)


def test_native_evidence_keeps_input_order_after_mutation() -> None:
    payload = deepcopy(ACTIONS["inputs"]["native"])
    decoded = decode_native(payload, SPACE)
    payload["positions"].clear()
    payload["joint_names"].reverse()
    assert decoded.original["joint_names"] == ("wrist", "shoulder", "elbow")
    assert decoded.original["positions"] == (0.75, 0.25, -0.5)
    assert decoded.action.positions_rad == (0.25, -0.5, 0.75)


def test_access_uses_current_owner_and_trusted_space(cell: Cell) -> None:
    action = decode_tensor(ACTIONS["inputs"]["tensor"], SPACE).action
    assert check_action(cell, "A", action, SPACE).outcome == "allowed"
    pending = handoff(cell, SPACE.interface, Revoke("A", "B")).cell
    assert check_action(pending, "A", action, SPACE).outcome == "refused"
    assert check_action(pending, "B", action, SPACE).outcome == "refused"
    relabeled = replace(action, space=replace(SPACE, joints=SPACE.joints[::-1]))
    assert check_action(cell, "A", relabeled, SPACE).outcome == "space_mismatch"


def test_resource_map_must_agree_with_space() -> None:
    interface = Interface(SPACE.interface, "gripper", "control")
    cell = Cell(ResourceMap("trial", (interface,), {}), {"gripper": Owned("A", 7)})
    action = decode_native(ACTIONS["inputs"]["native"], SPACE).action
    assert check_action(cell, "A", action, SPACE).outcome == "resource_mismatch"


@given(
    names=st.permutations(SPACE.joints),
    positions=st.tuples(*(st.floats(lo, hi) for lo, hi in SPACE.limits_rad)),
    hold_ns=st.integers(1, SPACE.max_hold_ns),
)
def test_round_trip_preserves_each_joint_and_hold(
    names: list[str], positions: tuple[float, ...], hold_ns: int
) -> None:
    target = JointTarget(SPACE, positions, hold_ns)
    native = encode_native(target, joint_names=tuple(names))
    assert native["positions"] == [
        positions[SPACE.joints.index(name)] for name in names
    ]
    decoded = decode_native(native, SPACE).action
    assert decoded == target
    assert decode_tensor(encode_tensor(decoded), SPACE).action == target


@pytest.mark.parametrize(
    "names", [("wrist", "wrist", "elbow"), ("wrist", "elbow", "x")]
)
def test_native_output_requires_a_permutation(names: tuple[str, ...]) -> None:
    action = decode_tensor(ACTIONS["inputs"]["tensor"], SPACE).action
    with pytest.raises(ActionError, match="irreversible_conversion"):
        encode_native(action, joint_names=names)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"joints": ("wrist", "wrist", "elbow")}, "duplicate_joint"),
        ({"limits_rad": ((-1, 1),)}, "wrong_dimension"),
        ({"limits_rad": ((2, 1),) * 3}, "invalid_limits"),
        ({"max_hold_ns": 0}, "invalid_hold"),
    ],
)
def test_invalid_space(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(ActionError, match=reason):
        replace(SPACE, **changes)


def test_encoded_values_are_independent_of_the_target() -> None:
    target = JointTarget(SPACE, (-1, 1.5, -2), 1)
    output = encode_native(target)
    assert output["joint_names"] == list(SPACE.joints)
    assert decode_native(output, SPACE).action == target
    positions = output["positions"]
    assert isinstance(positions, list)
    positions.clear()
    assert target.positions_rad == (-1, 1.5, -2)


def test_integer_that_would_round_is_rejected() -> None:
    space = replace(SPACE, limits_rad=((-1e20, 1e20),) * 3)
    with pytest.raises(ActionError, match="irreversible_conversion"):
        JointTarget(space, (2**53 + 1, 0, 0), 1)
