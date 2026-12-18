from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from math import isfinite
from threading import current_thread
from time import monotonic_ns
from typing import Protocol

from cosi.execution.client import Message
from cosi.execution.protocol import Evidence, encode
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import (
    AuthorizedCommand,
    ExecutionLimits,
    authorize,
    dispatch_check,
    uint,
)
from cosi.kernel.observations import Proposal, authorize_proposal
from cosi.kernel.resources import Cell, confirm_retirement, handoff
from cosi.kernel.step import Owned, RequestGrant, Revoke, Transferring
from cosi.supervisor.records import Event, Reply


@dataclass(frozen=True, slots=True)
class Dispatch:
    outcome: str
    message: Message | None = None


@dataclass(frozen=True, slots=True)
class Submission:
    action: JointTarget
    expires_ns: int


type RequestInput = Submission | Proposal | RequestGrant


def _recorded_input(content: RequestInput, outcome: str) -> Message:
    data = asdict(content)
    if isinstance(content, Proposal) and outcome != "approved":
        for frame in data["job"]["snapshot"]["frames"]:
            value = frame["value"]
            if isinstance(value, float) and not isfinite(value):
                frame["value"] = {"nonfinite": str(value)}
    return data


@dataclass(frozen=True, slots=True)
class Request:
    content: RequestInput
    outcome: str
    command_id: int | None = None


@dataclass(frozen=True, slots=True)
class Client:
    _supervisor: Supervisor
    actor: str

    def submit(self, request_id: str, action: JointTarget, *, expires_ns: int) -> Reply:
        if not uint(expires_ns):
            raise ValueError("Invalid expiry")
        return self._supervisor._request(
            self.actor, request_id, Submission(action, expires_ns)
        )

    def submit_proposal(self, request_id: str, proposal: Proposal) -> Reply:
        return self._supervisor._request(self.actor, request_id, proposal)

    def request_control(self, request_id: str) -> Reply:
        return self._supervisor._request(
            self.actor, request_id, RequestGrant(self.actor)
        )

    def status(self, request_id: str) -> Reply:
        return self._supervisor._status(self.actor, request_id)


class JournalWriter(Protocol):
    def start(
        self,
        cell: Cell,
        space: JointSpace,
        limits: ExecutionLimits,
        first_command_id: int,
        /,
    ) -> None: ...

    def append(self, event: Event, payload: Message, /) -> None: ...

    def flush(self) -> None: ...

    @property
    def failed(self) -> bool: ...


class Supervisor:
    def __init__(
        self,
        cell: Cell,
        space: JointSpace,
        limits: ExecutionLimits,
        *,
        clock: Callable[[], int] = monotonic_ns,
        first_command_id: int = 1,
        journal: JournalWriter | None = None,
    ):
        binding = cell.resources.by_name.get(space.interface)
        initial = cell.ownership.get(space.resource)
        if (
            not cell.resources.session
            or binding is None
            or binding.mode != "control"
            or binding.resource != space.resource
            or not isinstance(initial, Owned)
            or not initial.owner
            or not uint(initial.generation)
            or not uint(first_command_id)
            or limits.max_hold_ns > space.max_hold_ns
        ):
            raise ValueError("Invalid supervisor session")
        self._cell = cell
        self._space = space
        self._limits = limits
        self._writer = current_thread()
        self._clock = clock
        self._next_id = first_command_id
        self._last_released = -1
        self._requests: dict[tuple[str, str], Request] = {}
        self._commands: dict[int, AuthorizedCommand] = {}
        self._dispatch: dict[int, str] = {}
        self._evidence = Evidence()
        self._events: list[Event] = []
        self._journal = journal
        if journal is not None:
            journal.start(cell, space, limits, first_command_id)

    def _record(self, event: Event, **payload: object) -> None:
        if self._journal is not None:
            self._journal.append(event, payload)
        self._events.append(event)

    @property
    def cell(self) -> Cell:
        return self._cell

    @property
    def events(self) -> tuple[Event, ...]:
        return tuple(self._events)

    def _now(self, *, flush: bool = False) -> int:
        if current_thread() is not self._writer:
            raise RuntimeError("Process events on the session thread")
        if flush and self._journal is not None:
            self._journal.flush()
        now = self._clock()
        if not uint(now) or (self._events and now < self._events[-1].observed_ns):
            raise ValueError("Invalid supervisor clock")
        return now

    def client(self, actor: str) -> Client:
        if not actor:
            raise ValueError("Missing actor")
        return Client(self, actor)

    def _status(self, actor: str, request_id: str, *, retry: bool = False) -> Reply:
        record = self._requests.get((actor, request_id))
        if record is None:
            return Reply("unknown_request")
        key = record.command_id
        if key is None:
            return Reply(record.outcome, retry=retry)
        return Reply(
            record.outcome,
            key,
            retry,
            self._dispatch.get(key, "pending"),
            self._evidence.execution(key),
        )

    def _request(self, actor: str, request_id: str, content: RequestInput) -> Reply:
        if not request_id:
            raise ValueError("Missing request ID")
        now = self._now()
        key = (actor, request_id)
        previous = self._requests.get(key)
        next_cell = self._cell
        command = None
        if previous is None:
            reply, next_cell, command = self._decide(actor, content, now)
        elif previous.content != content:
            reply = Reply("conflict")
        else:
            reply = self._status(actor, request_id, retry=True)
        if isinstance(content, Submission):
            operation = "submit"
        elif isinstance(content, Proposal):
            operation = "proposal"
        else:
            operation = "grant"
        event = Event(
            len(self._events) + 1,
            now,
            operation,
            reply.outcome,
            actor,
            request_id,
            reply.command_id,
            reply.retry,
            generation=command.generation if command else None,
        )
        self._record(
            event,
            input=_recorded_input(content, reply.outcome)
            if self._journal is not None
            else None,
            command=encode(command)
            if self._journal is not None and command is not None
            else None,
        )
        if previous is not None:
            return reply
        self._cell = next_cell
        if command is not None:
            self._commands[command.id] = command
            self._next_id += 1
        self._requests[key] = Request(content, reply.outcome, reply.command_id)
        return self._status(actor, request_id)

    def _decide(
        self, actor: str, content: RequestInput, now: int
    ) -> tuple[Reply, Cell, AuthorizedCommand | None]:
        if isinstance(content, RequestGrant):
            transition = handoff(self._cell, self._space.interface, content)
            return Reply(transition.outcome), transition.cell, None
        if isinstance(content, Proposal):
            if content.job.snapshot.actor != actor:
                return Reply("refused"), self._cell, None
            if content.job.space != self._space:
                return Reply("space_mismatch"), self._cell, None
            result = authorize_proposal(
                self._cell, content, self._limits, now, command_id=self._next_id
            )
        else:
            result = authorize(
                self._cell,
                actor,
                content.action,
                self._space,
                self._limits,
                command_id=self._next_id,
                now_ns=now,
                expires_ns=content.expires_ns,
            )
        if isinstance(result, str):
            return Reply(result), self._cell, None
        return Reply("approved", result.id), self._cell, result

    def dispatch(self, command_id: int) -> Dispatch:
        now = self._now(flush=True)
        command = self._commands.get(command_id) if uint(command_id) else None
        if command is None:
            result = Dispatch("unknown_command")
        elif command_id in self._dispatch:
            prior = self._dispatch[command_id]
            result = Dispatch("already_dispatched" if prior == "dispatched" else prior)
        else:
            check = dispatch_check(self._cell, command, self._space, now, self._limits)
            if check != "ready":
                result = Dispatch(check)
            elif command_id <= self._last_released:
                result = Dispatch("out_of_order")
            else:
                result = Dispatch(
                    "dispatched", dict(op="receive", command=encode(command))
                )
        self._record(
            Event(
                len(self._events) + 1,
                now,
                "dispatch",
                result.outcome,
                command_id=command_id,
            )
        )
        if command is not None:
            self._dispatch.setdefault(command_id, result.outcome)
        if result.message is not None:
            self._last_released = command_id
        return result

    def revoke(self, owner: str, *, successor: str) -> str:
        if not successor:
            raise ValueError("Missing successor")
        now = self._now()
        transition = handoff(
            self._cell, self._space.interface, Revoke(owner, successor)
        )
        outcome = transition.outcome
        self._cell = transition.cell
        resource = self._space.resource
        state = self._cell.ownership[resource]
        if (
            outcome == "revoked"
            and isinstance(state, Transferring)
            and not uint(state.target_generation)
        ):
            blocked = Transferring(successor, state.target_generation - 1, "blocked")
            self._cell = replace(
                self._cell, ownership={**self._cell.ownership, resource: blocked}
            )
            outcome = "generation_exhausted"
        if self._journal is not None and self._journal.failed:
            return outcome
        self._record(
            Event(
                len(self._events) + 1,
                now,
                "revoke",
                outcome,
                actor=owner,
                successor=successor,
            )
        )
        return outcome

    def retirement_request(self) -> Message:
        state = self._cell.ownership[self._space.resource]
        if not isinstance(state, Transferring) or state.status != "waiting":
            raise ValueError("No pending retirement")
        return dict(
            op="retire",
            session=self._cell.resources.session,
            resource=self._space.resource,
            generation=state.target_generation,
        )

    def observe(self, report: Message) -> str:
        now = self._now()
        event = report.get("event")
        if not isinstance(event, str):
            raise ValueError("Missing report event")
        outcome, next_cell = self._classify(report, event)
        self._record(
            Event(
                len(self._events) + 1,
                now,
                event,
                outcome,
                command_id=report.get("id"),
                reported_ns=report.get("at_ns"),
                generation=report.get("generation"),
            ),
            report=report,
        )
        self._cell = next_cell
        if outcome == event and "id" in report:
            self._evidence.observe(report)
        return outcome

    def _classify(self, report: Message, event: str) -> tuple[str, Cell]:
        session = self._cell.resources.session
        resource = self._space.resource
        if report.get("session", session) != session:
            return "wrong_session", self._cell
        if report.get("resource", resource) != resource:
            return "wrong_resource", self._cell
        if event == "retired":
            generation = report.get("generation")
            if (
                "session" not in report
                or "resource" not in report
                or generation is None
                or not uint(generation)
            ):
                return "invalid_report", self._cell
            transition = confirm_retirement(self._cell, session, resource, generation)
            return transition.outcome, transition.cell
        if "id" in report:
            key = report["id"]
            if not uint(key) or self._dispatch.get(key) != "dispatched":
                return "unknown_command", self._cell
        return event, self._cell
