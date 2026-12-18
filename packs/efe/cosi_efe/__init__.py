from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import chain
from math import isfinite
from time import monotonic_ns
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cosi.kernel.resources import Cell

PROTOCOL = "eai-standard/3.0"


@dataclass(frozen=True, slots=True)
class Description:
    run: str
    robot: str
    setting: str
    layout: tuple[str, ...]
    native_actions: tuple[str, ...]
    reset_budget: int
    slowdown: float | None
    counter: str
    episode: int | None


@dataclass(frozen=True, slots=True)
class Sample:
    steps: int
    sim_time_s: float | None
    time_s: float | None
    time_left_s: float | None
    received_ns: int
    values: tuple[float, ...]
    done: bool


@dataclass(frozen=True, slots=True)
class Binding:
    session: str
    resource: str
    actor: str
    interface: str
    description: Description


@dataclass(frozen=True, slots=True)
class Observations:
    binding: Binding
    samples: Iterator[Sample]


def _names(items: Any) -> tuple[str, ...]:
    if (
        not isinstance(items, (list, tuple))
        or not items
        or not all(isinstance(v, str) and v.strip() for v in items)
        or len(set(items)) != len(items)
    ):
        raise ValueError("invalid exam layout or action names")
    return tuple(items)


def _count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid exam counter")
    return value


def _number(value: Any) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("invalid exam number")
    return float(value)


def _seconds(value: Any) -> float | None:
    if value is None:
        return None
    seconds = _number(value)
    if seconds < 0:
        raise ValueError("invalid exam time")
    return seconds


def _decode(row: Mapping[str, Any]) -> tuple[Description, Sample]:
    if row.get("protocol") != PROTOCOL or row.get("setting") not in (
        "standard",
        "realtime",
    ):
        raise ValueError("unsupported exam protocol or setting")
    for key in ("robot", "run"):
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"invalid exam {key}")
    slowdown = row.get("slowdown")
    if row["setting"] == "realtime":
        if _number(slowdown) <= 0:
            raise ValueError("invalid exam slowdown")
    elif slowdown is not None:
        raise ValueError("unexpected standard slowdown")
    if row.get("counter") not in ("control_steps", "physics_steps"):
        raise ValueError("invalid exam counter type")
    episode = row.get("episode")
    desc = Description(
        row["run"],
        row["robot"],
        row["setting"],
        _names(row.get("layout")),
        _names(row.get("native_actions")),
        _count(row.get("reset_budget")),
        slowdown,
        row["counter"],
        None if episode is None else _count(episode),
    )
    values = row.get("values")
    if (
        not isinstance(values, (list, tuple))
        or len(values) != len(desc.layout)
        or type(row.get("done")) is not bool
    ):
        raise ValueError("invalid exam observation")
    return desc, Sample(
        _count(row.get("steps")),
        _seconds(row.get("sim_time_s")),
        _seconds(row.get("time_s")),
        _seconds(row.get("time_left_s")),
        _count(row.get("received_ns")),
        tuple(_number(v) for v in values),
        row["done"],
    )


def capture(robot: Any, *, run: str) -> dict[str, Any]:
    spec = robot.spec()
    if spec.get("protocol") != PROTOCOL:
        raise ValueError("unsupported exam protocol")
    timing = spec["timing"]
    realtime = timing.get("realtime", False)
    if type(realtime) is not bool:
        raise ValueError("invalid exam timing")
    layout = _names(spec["proprio_layout"])
    actions = [name for name in spec["action_types"] if name != "not_yet"]
    meta = robot.get_obs(cameras=[], last_s=0).meta
    received = monotonic_ns()
    if (
        meta.get("ok") is False
        or meta.get("stopped")
        or _names(meta["proprio"]["layout"]) != layout
    ):
        raise ValueError("invalid exam response or changed layout")
    counter = "control_steps" if "control_steps" in meta else "physics_steps"
    row = dict(
        protocol=PROTOCOL,
        run=run,
        robot=spec["robot"],
        setting="realtime" if realtime else "standard",
        slowdown=timing.get("slowdown") if realtime else None,
        layout=list(layout),
        native_actions=actions,
        reset_budget=spec["budget"]["reset"],
        episode=meta.get("episode"),
        counter=counter,
        steps=meta[counter],
        sim_time_s=meta.get("sim_time_s"),
        time_s=meta.get("time_s"),
        time_left_s=meta.get("time_left_s"),
        received_ns=received,
        values=list(meta["proprio"]["now"]),
        done=meta["done"],
    )
    _decode(row)
    return row


def bind(
    cell: Cell,
    actor: str,
    source: Iterable[Mapping[str, Any]],
    *,
    setting: str,
    interface: str = "efe.proprio",
) -> Observations:
    from cosi.kernel.resources import check_access

    access = check_access(cell, interface, actor, "observe")
    if (
        not actor
        or not cell.resources.session
        or not access.resource
        or access.outcome != "allowed"
    ):
        raise PermissionError("cannot observe exam")
    if setting not in ("standard", "realtime"):
        raise ValueError("unsupported exam setting")
    rows = iter(source)
    try:
        description, first = _decode(next(rows))
    except StopIteration as error:
        raise TimeoutError("no exam observation") from error
    if description.setting != setting:
        raise ValueError("exam setting mismatch")

    def remaining() -> Iterator[Sample]:
        previous = first
        while not previous.done:
            try:
                current, sample = _decode(next(rows))
            except StopIteration:
                return
            if current != description:
                raise ValueError("exam binding changed")
            if (
                sample.received_ns < previous.received_ns
                or sample.steps < previous.steps
                or (
                    previous.sim_time_s is not None
                    and (
                        sample.sim_time_s is None
                        or sample.sim_time_s < previous.sim_time_s
                    )
                )
            ):
                raise ValueError("exam clock regressed")
            yield sample
            previous = sample

    binding = Binding(
        cell.resources.session, access.resource, actor, interface, description
    )
    return Observations(binding, chain((first,), remaining()))
