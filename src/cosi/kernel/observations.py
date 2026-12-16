from dataclasses import dataclass
from math import isfinite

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
            or len(set(sources)) != len(sources)
            or not all(sources)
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
    if frame.clock_id != "monotonic":
        return "wrong_clock"
    if (
        not uint(frame.captured_ns)
        or not uint(frame.received_ns)
        or not uint(frame.sequence)
        or type(frame.value) not in (float, int)
        or not isfinite(frame.value)
    ):
        return "invalid_frame"
    if frame.captured_ns > frame.received_ns:
        return "future_capture"
    return None


def prepare(
    cell: Cell, snapshot: Snapshot, space: JointSpace, job_id: int
) -> Job | str:
    if snapshot.session != cell.resources.session:
        return "wrong_session"
    if not uint(job_id):
        return "invalid_command"
    if any(
        check_access(cell, f.source, snapshot.actor, "observe").outcome != "allowed"
        for f in snapshot.frames
    ):
        return "refused"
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
        not all(
            uint(t)
            for t in (
                snapshot.selected_ns,
                snapshot.fresh_until_ns,
                proposal.started_ns,
                proposal.finished_ns,
                now_ns,
            )
        )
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
