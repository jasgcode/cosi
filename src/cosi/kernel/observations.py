from dataclasses import dataclass
from sys import float_info

from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import (
    AuthorizedCommand,
    ExecutionLimits,
    authorize,
    uint,
)
from cosi.kernel.resources import Cell, check_access
from cosi.kernel.step import Owned


@dataclass(frozen=True, slots=True)
class Frame:
    source: str
    sequence: int
    captured_ns: int
    received_ns: int
    value: float
    clock_id: str = "monotonic"


@dataclass(frozen=True, slots=True)
class Requirements:
    sources: tuple[str, ...]
    max_age_ns: int
    max_skew_ns: int
    history: int = 1
    max_gap_ns: int | None = None

    def __post_init__(self) -> None:
        sources = tuple(self.sources)
        if (
            not sources
            or not all(isinstance(s, str) and s for s in sources)
            or len(set(sources)) != len(sources)
            or not uint(self.max_age_ns)
            or not self.max_age_ns
            or not uint(self.max_skew_ns)
            or not uint(self.history)
            or (self.max_gap_ns is not None and not uint(self.max_gap_ns))
            or not self.history
        ):
            raise ValueError("Invalid observation requirements")
        object.__setattr__(self, "sources", sources)


@dataclass(frozen=True, slots=True)
class Snapshot:
    id: int
    session: str
    actor: str
    selected_ns: int
    frames: tuple[Frame, ...]
    fresh_until_ns: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "frames", tuple(self.frames))


@dataclass(frozen=True, slots=True)
class Job:
    id: int
    snapshot: Snapshot
    space: JointSpace
    generation: int


@dataclass(frozen=True, slots=True)
class Proposal:
    job: Job
    started_ns: int
    finished_ns: int
    action: JointTarget


def check_frame(frame: Frame) -> str | None:
    if (
        not isinstance(frame, Frame)
        or not isinstance(frame.source, str)
        or not frame.source
    ):
        return "invalid_frame"
    if frame.clock_id != "monotonic":
        return "wrong_clock"
    if (
        not uint(frame.captured_ns)
        or not uint(frame.received_ns)
        or not uint(frame.sequence)
        or type(frame.value) not in (float, int)
        or not -float_info.max <= frame.value <= float_info.max
    ):
        return "invalid_frame"
    if frame.captured_ns > frame.received_ns:
        return "future_capture"
    return None


def check_history(
    series: list[Frame], req: Requirements, after: int | None
) -> str | None:
    if len(series) < req.history or (
        after is not None and series[-1].sequence <= after
    ):
        return "missing"
    gap = req.max_gap_ns
    if gap is not None and any(
        b.captured_ns - a.captured_ns > gap
        for a, b in zip(series, series[1:], strict=False)
    ):
        return "gap"
    return None


def snapshot_expiry(newest: list[int], req: Requirements, now_ns: int) -> int | str:
    earliest = min(newest)
    expires = earliest + req.max_age_ns
    if now_ns >= expires:
        return "stale"
    if max(newest) - earliest > req.max_skew_ns:
        return "skew"
    return expires


def check_snapshot(cell: Cell, snapshot: Snapshot) -> str | None:
    if not uint(snapshot.id):
        return "invalid_snapshot"
    if not uint(snapshot.selected_ns) or not uint(snapshot.fresh_until_ns):
        return "invalid_time"
    if not snapshot.frames:
        return "missing"
    streams: dict[str, list[Frame]] = {}
    for frame in snapshot.frames:
        if reason := check_frame(frame):
            return reason
        if frame.received_ns > snapshot.selected_ns:
            return "future_observation"
        series = streams.setdefault(frame.source, [])
        if series and (
            frame.sequence <= series[-1].sequence
            or frame.captured_ns < series[-1].captured_ns
            or frame.received_ns < series[-1].received_ns
        ):
            return "out_of_order"
        series.append(frame)
    for source in streams:
        if check_access(cell, source, snapshot.actor, "observe").outcome != "allowed":
            return "refused"
    if snapshot.selected_ns >= snapshot.fresh_until_ns:
        return "stale"
    if cell.observation_requirements is None:
        return None
    return _check_requirements(snapshot, streams, cell.observation_requirements)


def _check_requirements(
    snapshot: Snapshot, streams: dict[str, list[Frame]], req: Requirements
) -> str | None:
    if streams.keys() - req.sources:
        return "unexpected_source"
    if len(streams) < len(req.sources):
        return "missing"
    newest: list[int] = []
    for series in streams.values():
        if len(series) > req.history:
            return "unexpected_history"
        if reason := check_history(series, req, after=None):
            return reason
        newest.append(series[-1].captured_ns)
    expires = snapshot_expiry(newest, req, snapshot.selected_ns)
    if isinstance(expires, str):
        return expires
    if snapshot.fresh_until_ns > expires:
        return "invalid_freshness"
    return None


def prepare(
    cell: Cell, snapshot: Snapshot, space: JointSpace, job_id: int
) -> Job | str:
    if snapshot.session != cell.resources.session:
        return "wrong_session"
    if not uint(job_id):
        return "invalid_command"
    if reason := check_snapshot(cell, snapshot):
        return reason
    state = cell.ownership.get(space.resource)
    if not isinstance(state, Owned) or state.owner != snapshot.actor:
        return "refused"
    return Job(job_id, snapshot, space, state.generation)


def authorize_proposal(
    cell: Cell,
    proposal: Proposal,
    limits: ExecutionLimits,
    now_ns: int,
    *,
    command_id: int | None = None,
) -> AuthorizedCommand | str:
    job = proposal.job
    snapshot = job.snapshot
    current = prepare(cell, snapshot, job.space, job.id)
    if isinstance(current, str):
        return current
    if current.generation != job.generation:
        return "stale_generation"
    if (
        not all(uint(t) for t in (proposal.started_ns, proposal.finished_ns, now_ns))
        or not snapshot.selected_ns
        <= proposal.started_ns
        <= proposal.finished_ns
        <= now_ns
    ):
        return "invalid_time"
    if now_ns >= snapshot.fresh_until_ns:
        return "stale"
    return authorize(
        cell,
        snapshot.actor,
        proposal.action,
        job.space,
        limits,
        command_id=job.id if command_id is None else command_id,
        now_ns=now_ns,
        expires_ns=min(
            snapshot.fresh_until_ns, now_ns + limits.max_authorization_horizon_ns
        ),
    )
