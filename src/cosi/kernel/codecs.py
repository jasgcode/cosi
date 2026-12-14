from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from cosi.kernel.actions import ActionError, JointSpace, JointTarget


@dataclass(frozen=True, slots=True)
class Decoded:
    action: JointTarget
    original: Mapping[str, object]


def _header(data: dict[str, object], space: JointSpace, fields: set[str]) -> int:
    required = {"space", "unit", "hold_ns"} | fields
    if data.keys() - required:
        raise ActionError("unsupported_fields")
    if required - data.keys():
        raise ActionError("missing_conversion_context")
    if data["space"] != space.id:
        raise ActionError("unknown_action_space")
    if data["unit"] != "rad":
        raise ActionError("unsupported_unit")
    hold_ns = data["hold_ns"]
    if type(hold_ns) is not int:
        raise ActionError("invalid_hold")
    return hold_ns


def _vector(values: object, size: int) -> tuple[Any, ...]:
    if not isinstance(values, (list, tuple)) or len(values) != size:
        raise ActionError("wrong_dimension")
    return tuple(values)


def decode_tensor(payload: Mapping[str, object], space: JointSpace) -> Decoded:
    data = dict(payload)
    hold_ns = _header(data, space, {"values"})
    (row,) = _vector(data["values"], 1)
    positions = _vector(row, len(space.joints))
    data["values"] = (positions,)
    return Decoded(JointTarget(space, positions, hold_ns), MappingProxyType(data))


def decode_native(payload: Mapping[str, object], space: JointSpace) -> Decoded:
    data = dict(payload)
    hold_ns = _header(data, space, {"joint_names", "positions"})
    names = _vector(data["joint_names"], len(space.joints))
    positions = _vector(data["positions"], len(space.joints))
    if not all(isinstance(name, str) for name in names):
        raise ActionError("unknown_joint")
    if len(set(names)) != len(names):
        raise ActionError("duplicate_joint")
    by_name = dict(zip(names, positions, strict=True))
    if by_name.keys() != set(space.joints):
        raise ActionError("unknown_joint")
    ordered = tuple(by_name[name] for name in space.joints)
    data["joint_names"] = names
    data["positions"] = positions
    return Decoded(JointTarget(space, ordered, hold_ns), MappingProxyType(data))


def _metadata(action: JointTarget) -> dict[str, object]:
    return {"space": action.space.id, "unit": "rad", "hold_ns": action.hold_ns}


def encode_tensor(action: JointTarget) -> dict[str, object]:
    return {**_metadata(action), "values": [list(action.positions_rad)]}


def encode_native(
    action: JointTarget, *, joint_names: tuple[str, ...] | None = None
) -> dict[str, object]:
    joints = action.space.joints
    names = joints if joint_names is None else tuple(joint_names)
    if len(names) != len(joints) or set(names) != set(joints):
        raise ActionError("irreversible_conversion")
    positions = dict(zip(joints, action.positions_rad, strict=True))
    return {
        **_metadata(action),
        "joint_names": list(names),
        "positions": [positions[name] for name in names],
    }
