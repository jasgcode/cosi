from dataclasses import dataclass
from typing import Any

from cosi.kernel.authorization import uint


@dataclass(slots=True)
class Watchdog:
    timeout_ns: int
    deadline_ns: int | None = None
    sequence: int | None = None
    trip: dict[str, Any] | None = None

    def due(self) -> int | None:
        return self.deadline_ns if self.trip is None else None

    def renew(self, now: int, sequence: int, issued: int) -> str:
        if not self.timeout_ns:
            return "watchdog_disabled"
        deadline = issued + self.timeout_ns
        if issued > now or not uint(deadline):
            return "invalid_heartbeat"
        if self.trip is not None:
            return "watchdog_expired"
        if (
            deadline <= now
            or (self.sequence is not None and sequence <= self.sequence)
            or (self.deadline_ns is not None and deadline <= self.deadline_ns)
        ):
            return "stale_heartbeat"
        self.sequence = sequence
        self.deadline_ns = deadline
        return "heartbeat"
