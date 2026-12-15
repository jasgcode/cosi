from dataclasses import asdict, dataclass, field
from math import isfinite
from typing import Any

from cosi.execution.watchdog import Watchdog
from cosi.kernel.authorization import ExecutionLimits, uint

type Message = dict[str, Any]


def number(n: object) -> bool:
    return isinstance(n, (float, int)) and not isinstance(n, bool) and isfinite(n)


@dataclass(frozen=True, slots=True)
class Config:
    session: str
    resource: str
    generation: int
    space: str
    limits_rad: list[list[float]]
    max_hold_ns: int
    max_authorization_horizon_ns: int
    execution_reserve_ns: int = 0
    preempt_latency_ns: int = 0
    watchdog_timeout_ns: int = 0
    limits: ExecutionLimits = field(init=False)

    def __post_init__(self) -> None:
        if not all(
            isinstance(s, str) and s for s in (self.session, self.resource, self.space)
        ):
            raise ValueError
        object.__setattr__(
            self,
            "limits",
            ExecutionLimits(
                self.max_hold_ns,
                self.max_authorization_horizon_ns,
                self.execution_reserve_ns,
            ),
        )
        if not all(
            uint(n)
            for n in (
                self.generation,
                self.preempt_latency_ns,
                self.watchdog_timeout_ns,
            )
        ):
            raise ValueError
        if not self.limits_rad or not isinstance(self.limits_rad, list):
            raise ValueError
        for lo, hi in self.limits_rad:
            if not number(lo) or not number(hi) or lo > hi:
                raise ValueError


@dataclass(frozen=True, slots=True)
class Command:
    id: int
    session: str
    resource: str
    owner: str
    generation: int
    space: str
    positions_rad: list[float]
    hold_ns: int
    issued_ns: int
    not_before_ns: int
    expires_ns: int

    def __post_init__(self) -> None:
        if not all(
            uint(n)
            for n in (
                self.id,
                self.generation,
                self.hold_ns,
                self.issued_ns,
                self.not_before_ns,
                self.expires_ns,
            )
        ):
            raise ValueError
        if not all(
            isinstance(s, str)
            for s in (self.session, self.resource, self.owner, self.space)
        ):
            raise ValueError
        if not isinstance(self.positions_rad, list) or not all(
            map(number, self.positions_rad)
        ):
            raise ValueError


@dataclass(slots=True)
class Running:
    id: int
    end_ns: int
    due_ns: int


class Pack:
    def __init__(self, config: Config, *, external: bool = False):
        self.external = external
        self.config = config
        self.watchdog = Watchdog(config.watchdog_timeout_ns)
        self.generation = config.generation
        self.draining = False
        self.now_ns = 0
        self.seen: dict[int, Command] = {}
        self.cancelled: set[int] = set()
        self.last_id: int | None = None
        self.pending: Command | None = None
        self.running: Running | None = None
        self.dispatching: Command | None = None
        self.asynchronous = False
        self.retirement_confirmed = False
        self.starts: list[Command] = []
        self.peak_outstanding_ns = 0

    def inspect(self, now: int) -> Message:
        latest = now
        if self.dispatching:
            latest = max(latest, self.dispatching.expires_ns)
        if self.running:
            latest = max(latest, self.seen[self.running.id].expires_ns)
        if self.pending:
            latest = max(latest, self.pending.expires_ns)
        log: Message = dict(
            starts=[asdict(c) for c in self.starts],
            outstanding_ns=latest - now,
            peak_outstanding_ns=self.peak_outstanding_ns,
        )

        if self.watchdog.timeout_ns:
            log["watchdog"] = dict(
                deadline_ns=self.watchdog.deadline_ns, trip=self.watchdog.trip
            )
        return log

    def trip(self, now: int, reason: str) -> Message:
        self.now_ns = now
        event = dict(
            event=reason,
            at_ns=now,
            discarded_id=self.pending.id if self.pending else None,
            running_id=self.running.id if self.running else None,
        )
        if self.dispatching:
            event["dispatching_id"] = self.dispatching.id
        self.watchdog.trip = event
        self.pending = None
        if self.running:
            self._request_stop(self.running)
        return event

    def _heartbeat(self, msg: Message) -> str:
        if error := self._routing_error(msg["session"], msg["resource"]):
            return error
        if msg["generation"] != self.generation:
            return "stale_generation"
        if self.draining:
            return "draining"
        return self.watchdog.renew(self.now_ns, msg["sequence"], msg["issued_ns"])

    def _routing_error(self, session: str, resource: str) -> str | None:
        if session != self.config.session:
            return "wrong_session"
        if resource != self.config.resource:
            return "wrong_resource"
        return None

    def _check(self, cmd: Command) -> str | None:
        if cmd.generation != self.generation:
            return "stale_generation"
        if self.draining:
            return "draining"
        if self.watchdog.timeout_ns and self.watchdog.deadline_ns is None:
            return "watchdog_unarmed"
        limits = self.config.limits_rad
        if (
            cmd.space != self.config.space
            or not cmd.owner
            or not cmd.hold_ns
            or len(cmd.positions_rad) != len(limits)
            or any(
                not lo <= value <= hi
                for value, (lo, hi) in zip(cmd.positions_rad, limits, strict=True)
            )
        ):
            return "invalid_target"
        return self.config.limits.check(
            cmd.issued_ns, cmd.not_before_ns, cmd.expires_ns, cmd.hold_ns, self.now_ns
        )

    def _receive(self, cmd: Command) -> str:
        if error := self._routing_error(cmd.session, cmd.resource):
            return error
        if cmd.generation == self.generation and cmd.id in self.cancelled:
            return "cancelled_before_start"
        if previous := self.seen.get(cmd.id):
            return "duplicate" if cmd == previous else "conflict"
        if error := self._check(cmd):
            return error
        if self.last_id is not None and cmd.id <= self.last_id:
            return "out_of_order"
        if self.pending is not None:
            return "busy"
        self.seen[cmd.id] = cmd
        self.last_id = cmd.id
        self.pending = cmd
        self.peak_outstanding_ns = max(
            self.peak_outstanding_ns, cmd.expires_ns - self.now_ns
        )
        return "received"

    def _request_stop(self, running: Running) -> str:
        latency = self.config.preempt_latency_ns
        if not latency:
            return "already_running"
        running.due_ns = min(running.due_ns, self.now_ns + latency)
        return "cancelling"

    def _cancel(self, session: str, resource: str, generation: int, key: int) -> str:
        if error := self._routing_error(session, resource):
            return error
        if generation != self.generation:
            return "stale_generation"
        if self.draining:
            return "draining"
        if key in self.cancelled:
            return "cancelled_before_start"
        if self.dispatching and self.dispatching.id == key:
            return "cancelling" if self.config.preempt_latency_ns else "dispatching"
        if self.running and self.running.id == key:
            return self._request_stop(self.running)
        if self.pending and self.pending.id == key:
            if self.now_ns >= self.pending.expires_ns:
                return "already_terminal"
            self.pending = None
        elif key in self.seen:
            return "already_terminal"
        elif self.last_id is not None and key <= self.last_id:
            return "out_of_order"
        self.cancelled.add(key)
        return "cancelled_before_start"

    def _advance(self) -> Message:
        if (
            self.pending
            and self.pending.expires_ns <= self.now_ns
            and (self.running is None or self.pending.expires_ns < self.running.due_ns)
        ):
            expired = self.pending
            self.pending = None
            return {"event": "expired", "id": expired.id}
        if self.running is not None:
            if self.now_ns < self.running.due_ns:
                return {"event": "idle"}
            if self.external:
                return dict(event="poll", id=self.running.id)
            key, end = self.running.id, self.running.end_ns
            self.running = None
            if self.now_ns < end:
                return {"event": "preempted", "id": key}
            command = self.seen[key]
            cutoff = min(
                command.expires_ns, end - command.hold_ns + self.config.max_hold_ns
            )
            if self.now_ns > cutoff:
                return dict(event="overrun", id=key, overrun_ns=self.now_ns - cutoff)
            return {"event": "completed", "id": key}
        cmd = self.pending
        if cmd is None or self.now_ns < cmd.not_before_ns:
            return {"event": "idle"}
        self.pending = None
        if error := self._check(cmd):
            return {"event": error, "id": cmd.id}
        if self.external:
            if self.asynchronous:
                self.dispatching = cmd
            return dict(event="dispatch", id=cmd.id)
        self.start(cmd, self.now_ns)
        return {"event": "started", "id": cmd.id}

    def start(self, cmd: Command, at_ns: int) -> None:
        self.starts.append(cmd)
        end = at_ns + cmd.hold_ns
        self.running = Running(cmd.id, end, end)

    def _retire(self, session: str, resource: str, generation: int) -> Message:
        if error := self._routing_error(session, resource):
            return {"event": error}
        expected = self.generation if self.draining else self.generation + 1
        if generation != expected:
            return {"event": "wrong_generation"}
        self.generation = generation
        self.cancelled.clear()
        self.pending = None
        self.draining = self.running is not None or self.dispatching is not None
        if self.dispatching:
            return {"event": "draining"}
        if self.running is not None:
            self._request_stop(self.running)
            return {"event": "draining"}
        if self.asynchronous and not self.retirement_confirmed:
            self.draining = True
            return {"event": "retiring"}
        self.retirement_confirmed = False
        self.watchdog = Watchdog(self.config.watchdog_timeout_ns)
        return {
            "event": "retired",
            "session": session,
            "resource": resource,
            "generation": generation,
        }

    def handle(self, msg: Message) -> Message:
        match msg:
            case {"op": "inspect"} if len(msg) == 1:
                return self.inspect(self.now_ns)
            case {"op": "receive", "now_ns": t, "command": data} if len(msg) == 3:
                cmd = Command(**data)
            case {
                "op": "retire",
                "now_ns": t,
                "session": str(),
                "resource": str(),
                "generation": g,
            } if len(msg) == 5 and uint(g):
                pass
            case {
                "op": "cancel",
                "now_ns": t,
                "session": str(),
                "resource": str(),
                "generation": g,
                "id": key,
            } if len(msg) == 6 and uint(g) and uint(key):
                pass
            case {
                "op": "heartbeat",
                "session": str(),
                "resource": str(),
                "generation": g,
                "sequence": seq,
                "issued_ns": issued,
                "now_ns": t,
            } if len(msg) == 7 and uint(g) and uint(seq) and uint(issued):
                pass
            case {"op": "advance", "now_ns": t} if len(msg) == 2:
                pass
            case _:
                raise ValueError
        if not uint(t):
            raise ValueError
        if t < self.now_ns:
            return {"event": "clock_regression", "at_ns": t}
        self.now_ns = t
        deadline = self.watchdog.due()
        if deadline is not None and t >= deadline:
            return self.trip(t, "watchdog_expired")
        if self.watchdog.trip is not None and msg["op"] != "advance":
            return dict(event="watchdog_expired", at_ns=t)
        if msg["op"] == "heartbeat":
            report = {"event": self._heartbeat(msg)}
        elif msg["op"] == "receive":
            report = {"event": self._receive(cmd), "id": cmd.id}
        elif msg["op"] == "cancel":
            report = {
                "event": self._cancel(
                    msg["session"], msg["resource"], msg["generation"], msg["id"]
                ),
                "id": msg["id"],
            }
        elif msg["op"] == "advance":
            report = self._advance()
        else:
            report = self._retire(msg["session"], msg["resource"], msg["generation"])
        return {**report, "at_ns": t}
