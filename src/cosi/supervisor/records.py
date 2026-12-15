from dataclasses import dataclass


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
