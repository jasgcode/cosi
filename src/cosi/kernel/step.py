from dataclasses import dataclass, replace
from typing import Literal, assert_never


@dataclass(frozen=True, slots=True)
class Owned:
    owner: str
    generation: int


@dataclass(frozen=True, slots=True)
class Transferring:
    successor: str
    target_generation: int
    status: Literal["waiting", "confirmed", "blocked"] = "waiting"


type State = Owned | Transferring


@dataclass(frozen=True, slots=True)
class Revoke:
    owner: str
    successor: str


@dataclass(frozen=True, slots=True)
class RetirementConfirmed:
    installed_generation: int


@dataclass(frozen=True, slots=True)
class RequestGrant:
    candidate: str


type Event = Revoke | RetirementConfirmed | RequestGrant


@dataclass(frozen=True, slots=True)
class Decision:
    state: State
    outcome: Literal[
        "revoked", "confirmed", "stale", "blocked", "granted", "refused", "ignored"
    ]


def step(state: State, event: Event) -> Decision:
    if isinstance(event, Revoke):
        if isinstance(state, Owned) and event.owner == state.owner:
            pending = Transferring(event.successor, state.generation + 1)
            return Decision(pending, "revoked")
        return Decision(state, "ignored")

    if isinstance(event, RequestGrant):
        if (
            isinstance(state, Transferring)
            and state.status == "confirmed"
            and event.candidate == state.successor
        ):
            owner = Owned(event.candidate, state.target_generation)
            return Decision(owner, "granted")
        return Decision(state, "refused")

    if isinstance(event, RetirementConfirmed):
        if isinstance(state, Owned):
            return Decision(state, "ignored")
        if event.installed_generation < state.target_generation:
            return Decision(state, "stale")
        if (
            state.status == "blocked"
            or event.installed_generation != state.target_generation
        ):
            return Decision(replace(state, status="blocked"), "blocked")
        return Decision(replace(state, status="confirmed"), "confirmed")

    assert_never(event)
