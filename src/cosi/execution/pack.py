from dataclasses import asdict, dataclass
from math import isfinite
from typing import Any

from cosi.kernel.authorization import uint, window_error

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

    def __post_init__(self) -> None:
        if not all(
            isinstance(s, str) and s for s in (self.session, self.resource, self.space)
        ):
            raise ValueError
        if (
            not uint(self.generation)
            or not uint(self.max_hold_ns)
            or not self.max_hold_ns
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
    not_before_ns: int
    expires_ns: int

    def __post_init__(self) -> None:
        if not all(
            uint(n)
            for n in (
                self.id,
                self.generation,
                self.hold_ns,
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


class Pack:
    def __init__(self, config: Config):
        self.config = config
        self.generation = config.generation
        self.draining = False
        self.now_ns = 0
        self.seen: dict[int, Command] = {}
        self.last_id: int | None = None
        self.pending: Command | None = None
        self.running: tuple[int, int] | None = None
        self.starts: list[Command] = []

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
        limits = self.config.limits_rad
        if (
            cmd.space != self.config.space
            or not cmd.owner
            or not 0 < cmd.hold_ns <= self.config.max_hold_ns
            or len(cmd.positions_rad) != len(limits)
            or any(
                not lo <= value <= hi
                for value, (lo, hi) in zip(cmd.positions_rad, limits, strict=True)
            )
        ):
            return "invalid_target"
        return window_error(
            max(self.now_ns, cmd.not_before_ns), cmd.expires_ns, cmd.hold_ns
        )

    def _receive(self, cmd: Command) -> str:
        if error := self._routing_error(cmd.session, cmd.resource):
            return error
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
        return "received"

    def _advance(self) -> Message:
        if self.running is not None:
            key, end = self.running
            if self.now_ns < end:
                return {"event": "idle"}
            self.running = None
            return {"event": "completed", "id": key}
        cmd = self.pending
        if cmd is None or self.now_ns < cmd.not_before_ns:
            return {"event": "idle"}
        self.pending = None
        if error := self._check(cmd):
            return {"event": error, "id": cmd.id}
        self.starts.append(cmd)
        self.running = (cmd.id, self.now_ns + cmd.hold_ns)
        return {"event": "started", "id": cmd.id}

    def _retire(self, session: str, resource: str, generation: int) -> Message:
        if error := self._routing_error(session, resource):
            return {"event": error}
        expected = self.generation if self.draining else self.generation + 1
        if generation != expected:
            return {"event": "wrong_generation"}
        self.generation = generation
        self.pending = None
        self.draining = self.running is not None
        if self.draining:
            return {"event": "draining"}
        return {
            "event": "retired",
            "session": session,
            "resource": resource,
            "generation": generation,
        }

    def handle(self, msg: Message) -> Message:
        match msg:
            case {"op": "inspect"} if len(msg) == 1:
                return {"starts": [asdict(c) for c in self.starts]}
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
            case {"op": "advance", "now_ns": t} if len(msg) == 2:
                pass
            case _:
                raise ValueError
        if not uint(t):
            raise ValueError
        if t < self.now_ns:
            return {"event": "clock_regression", "at_ns": t}
        self.now_ns = t
        if msg["op"] == "receive":
            report = {"event": self._receive(cmd), "id": cmd.id}
        elif msg["op"] == "advance":
            report = self._advance()
        else:
            report = self._retire(msg["session"], msg["resource"], msg["generation"])
        return {**report, "at_ns": t}
