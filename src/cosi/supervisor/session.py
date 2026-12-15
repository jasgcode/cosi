from collections.abc import Callable
from dataclasses import dataclass
from threading import current_thread
from time import monotonic_ns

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
from cosi.kernel.resources import Cell, confirm_retirement, handoff
from cosi.kernel.step import Owned, RequestGrant, Revoke, Transferring


@dataclass(frozen=True, slots=True)
class Event:
    sequence: int
    observed_ns: int
    operation: str
    outcome: str
    actor: str | None = None
    request_id: str | None = None
    command_id: int | None = None
    retry: bool = False
    reported_ns: int | None = None
    generation: int | None = None
    successor: str | None = None


@dataclass(frozen=True, slots=True)
class Reply:
    outcome: str
    command_id: int | None = None
    retry: bool = False
    dispatch: str | None = None
    execution: str = "unknown"


@dataclass(frozen=True, slots=True)
class Dispatch:
    outcome: str
    message: Message | None = None


@dataclass(frozen=True, slots=True)
class Submission:
    action: JointTarget
    expires_ns: int


@dataclass(frozen=True, slots=True)
class Request:
    content: Submission | RequestGrant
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

    def request_control(self, request_id: str) -> Reply:
        return self._supervisor._request(
            self.actor, request_id, RequestGrant(self.actor)
        )

    def status(self, request_id: str) -> Reply:
        return self._supervisor._status(self.actor, request_id)


class Supervisor:
    def __init__(
        self,
        cell: Cell,
        space: JointSpace,
        limits: ExecutionLimits,
        *,
        clock: Callable[[], int] = monotonic_ns,
        first_command_id: int = 1,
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

    @property
    def cell(self) -> Cell:
        return self._cell

    @property
    def events(self) -> tuple[Event, ...]:
        return tuple(self._events)

    def _now(self) -> int:
        if current_thread() is not self._writer:
            raise RuntimeError("Process events on the session thread")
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

    def _request(
        self, actor: str, request_id: str, content: Submission | RequestGrant
    ) -> Reply:
        if not request_id:
            raise ValueError("Missing request ID")
        now = self._now()
        key = (actor, request_id)
        previous = self._requests.get(key)
        if previous is not None and previous.content != content:
            reply = Reply("conflict")
        else:
            if previous is None:
                self._requests[key] = self._decide(actor, content, now)
            reply = self._status(actor, request_id, retry=previous is not None)
        operation = "submit" if isinstance(content, Submission) else "grant"
        self._events.append(
            Event(
                len(self._events) + 1,
                now,
                operation,
                reply.outcome,
                actor,
                request_id,
                reply.command_id,
                reply.retry,
            )
        )
        return reply

    def _decide(
        self, actor: str, content: Submission | RequestGrant, now: int
    ) -> Request:
        if isinstance(content, RequestGrant):
            transition = handoff(self._cell, self._space.interface, content)
            self._cell = transition.cell
            return Request(content, transition.outcome)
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
            return Request(content, result)
        self._commands[result.id] = result
        self._next_id += 1
        return Request(content, "approved", result.id)

    def dispatch(self, command_id: int) -> Dispatch:
        now = self._now()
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
                self._last_released = command_id
            self._dispatch[command_id] = result.outcome
        self._events.append(
            Event(
                len(self._events) + 1,
                now,
                "dispatch",
                result.outcome,
                command_id=command_id,
            )
        )
        return result

    def revoke(self, owner: str, *, successor: str) -> str:
        if not successor:
            raise ValueError("Missing successor")
        now = self._now()
        transition = handoff(
            self._cell, self._space.interface, Revoke(owner, successor)
        )
        self._cell = transition.cell
        self._events.append(
            Event(
                len(self._events) + 1,
                now,
                "revoke",
                transition.outcome,
                actor=owner,
                successor=successor,
            )
        )
        return transition.outcome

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
        outcome = self._apply_report(report, event)
        self._events.append(
            Event(
                len(self._events) + 1,
                now,
                event,
                outcome,
                command_id=report.get("id"),
                reported_ns=report.get("at_ns"),
                generation=report.get("generation"),
            )
        )
        return outcome

    def _apply_report(self, report: Message, event: str) -> str:
        session = self._cell.resources.session
        resource = self._space.resource
        if report.get("session", session) != session:
            return "wrong_session"
        if report.get("resource", resource) != resource:
            return "wrong_resource"
        if event == "retired":
            generation = report.get("generation")
            if (
                "session" not in report
                or "resource" not in report
                or generation is None
                or not uint(generation)
            ):
                return "invalid_report"
            transition = confirm_retirement(self._cell, session, resource, generation)
            self._cell = transition.cell
            return transition.outcome
        if "id" in report:
            key = report["id"]
            if not uint(key) or self._dispatch.get(key) != "dispatched":
                return "unknown_command"
            self._evidence.observe(report)
        return event
