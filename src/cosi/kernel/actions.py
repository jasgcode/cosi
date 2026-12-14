from dataclasses import dataclass
from math import isfinite

from cosi.kernel.resources import Cell, ResourceDecision, check_access


class ActionError(ValueError):
    pass


def _finite(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActionError("invalid_number")
    try:
        number = float(value)
    except OverflowError as error:
        raise ActionError("nonfinite_target") from error
    if not isfinite(number):
        raise ActionError("nonfinite_target")
    if number != value:
        raise ActionError("irreversible_conversion")
    return number


@dataclass(frozen=True, slots=True)
class JointSpace:
    id: str
    interface: str
    resource: str
    joints: tuple[str, ...]
    limits_rad: tuple[tuple[float, float], ...]
    max_hold_ns: int

    def __post_init__(self) -> None:
        joints = tuple(self.joints)
        limits = tuple((_finite(lo), _finite(hi)) for lo, hi in self.limits_rad)
        for name in (self.id, self.interface, self.resource, *joints):
            if not isinstance(name, str) or not name:
                raise ActionError("invalid_name")
        if not joints or len(joints) != len(limits):
            raise ActionError("wrong_dimension")
        if len(set(joints)) != len(joints):
            raise ActionError("duplicate_joint")
        if any(lo > hi for lo, hi in limits):
            raise ActionError("invalid_limits")
        if type(self.max_hold_ns) is not int or self.max_hold_ns <= 0:
            raise ActionError("invalid_hold")
        object.__setattr__(self, "joints", joints)
        object.__setattr__(self, "limits_rad", limits)


@dataclass(frozen=True, slots=True)
class JointTarget:
    space: JointSpace
    positions_rad: tuple[float, ...]
    hold_ns: int

    def __post_init__(self) -> None:
        if (
            type(self.hold_ns) is not int
            or not 0 < self.hold_ns <= self.space.max_hold_ns
        ):
            raise ActionError("invalid_hold")
        positions = tuple(_finite(value) for value in self.positions_rad)
        if len(positions) != len(self.space.joints):
            raise ActionError("wrong_dimension")
        for value, (lo, hi) in zip(positions, self.space.limits_rad, strict=True):
            if not lo <= value <= hi:
                raise ActionError("out_of_range_target")
        object.__setattr__(self, "positions_rad", positions)


def check_action(
    cell: Cell, actor: str, action: JointTarget, space: JointSpace
) -> ResourceDecision:
    if action.space != space:
        return ResourceDecision(cell, None, "space_mismatch")
    access = check_access(cell, space.interface, actor, "control")
    if access.resource is not None and access.resource != space.resource:
        return ResourceDecision(cell, access.resource, "resource_mismatch")
    return access
