from collections.abc import Iterable, Iterator, Mapping, Set
from dataclasses import dataclass
from itertools import chain
from math import isfinite
from typing import Any

from cosi.kernel.authorization import uint
from cosi.kernel.resources import Cell, check_access

type Packet = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Description:
    model: str = "ur7e"
    schema: str = "ur7e.joint_positions.v1"
    unit: str = "rad"
    capabilities: tuple[str, ...] = ("joint_positions",)
    joints: tuple[str, ...] = (
        "shoulder_pan_joint",
        "shoulder_lift_joint",
        "elbow_joint",
        "wrist_1_joint",
        "wrist_2_joint",
        "wrist_3_joint",
    )


@dataclass(frozen=True, slots=True)
class JointSample:
    positions_rad: tuple[float, ...]
    source_id: str
    source_ns: int
    clock_id: str
    received_ns: int


@dataclass(frozen=True, slots=True)
class Binding:
    description: Description
    session: str
    resource: str
    actor: str
    interface: str
    topic: str
    prefix: str
    source_id: str
    clock_id: str


@dataclass(frozen=True, slots=True)
class Observations:
    binding: Binding
    samples: Iterator[JointSample]


def _position(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid position")
    try:
        angle = float(value)
    except OverflowError as error:
        raise ValueError("invalid position") from error
    if not isfinite(angle):
        raise ValueError("nonfinite position")
    return angle


def _decode(row: Packet, topic: str, expected: tuple[str, ...]) -> JointSample:
    if row.get("topic") != topic:
        raise ValueError("unexpected topic")
    if type(row.get("publishers")) is not int or row["publishers"] != 1:
        raise ValueError("ambiguous publisher")
    for key in ("source_id", "clock_id"):
        value = row.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"invalid {key}")
    for key in ("source_ns", "received_ns"):
        if not uint(row.get(key)):
            raise ValueError(f"invalid {key}")
    names, positions = row.get("names"), row.get("positions")
    if not isinstance(names, (list, tuple)) or not isinstance(positions, (list, tuple)):
        raise ValueError("missing joint arrays")
    if len(names) != len(positions):
        raise ValueError("joint array length mismatch")
    arm = {}
    for name, value in zip(names, positions, strict=True):
        if not isinstance(name, str) or not name:
            raise ValueError("invalid joint name")
        if name not in expected:
            continue
        if name in arm:
            raise ValueError(f"duplicate joint {name}")
        arm[name] = _position(value)
    if missing := [name for name in expected if name not in arm]:
        raise ValueError(f"missing joints {missing}")
    return JointSample(
        tuple(arm[name] for name in expected),
        row["source_id"],
        row["source_ns"],
        row["clock_id"],
        row["received_ns"],
    )


def _remaining(
    rows: Iterator[Packet], binding: Binding, expected: tuple[str, ...], last: int
) -> Iterator[JointSample]:
    for row in rows:
        sample = _decode(row, binding.topic, expected)
        if (sample.source_id, sample.clock_id) != (binding.source_id, binding.clock_id):
            raise ValueError("observation source or clock changed")
        if sample.received_ns < last:
            raise ValueError("receipt clock regressed")
        last = sample.received_ns
        yield sample


@dataclass(frozen=True, slots=True)
class UR7e:
    resource: str = "arm"
    interface: str = "joint_states"
    topic: str = "/joint_states"
    prefix: str = ""

    def __post_init__(self) -> None:
        if (
            not isinstance(self.topic, str)
            or not self.topic.startswith("/")
            or not self.resource
            or not self.interface
            or not isinstance(self.prefix, str)
        ):
            raise ValueError("expected an absolute topic, interface and joint prefix")

    def describe(self) -> Description:
        return Description()

    def bind(
        self,
        cell: Cell,
        actor: str,
        source: Iterable[Packet],
        *,
        require: Set[str] = frozenset(),
    ) -> Observations:
        access = check_access(cell, self.interface, actor, "observe")
        if (
            access.outcome != "allowed"
            or not access.resource
            or access.resource != self.resource
            or not actor
            or not cell.resources.session
        ):
            raise PermissionError(f"cannot observe {self.interface}")
        description = self.describe()
        if missing := set(require).difference(description.capabilities):
            raise ValueError(f"unsupported capabilities: {sorted(missing)}")
        expected = tuple(self.prefix + name for name in description.joints)
        rows = iter(source)
        try:
            first = _decode(next(rows), self.topic, expected)
        except StopIteration as error:
            raise TimeoutError("no joint sample available") from error
        binding = Binding(
            description,
            cell.resources.session,
            access.resource,
            actor,
            self.interface,
            self.topic,
            self.prefix,
            first.source_id,
            first.clock_id,
        )
        rest = _remaining(rows, binding, expected, first.received_ns)
        return Observations(binding, chain((first,), rest))
