from collections.abc import Mapping
from dataclasses import InitVar, dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from cosi.kernel.step import (
    Event,
    Owned,
    RequestGrant,
    RetirementConfirmed,
    Revoke,
    State,
    step,
)

if TYPE_CHECKING:
    from cosi.kernel.observations import Requirements


type Mode = Literal["control", "observe"]


@dataclass(frozen=True, slots=True)
class Interface:
    name: str
    resource: str
    mode: Mode


@dataclass(frozen=True, slots=True)
class ResourceMap:
    session: str
    interfaces: InitVar[tuple[Interface, ...]]
    readers: Mapping[str, frozenset[str]]
    by_name: Mapping[str, Interface] = field(init=False)
    controlled: frozenset[str] = field(init=False)

    def __post_init__(self, interfaces: tuple[Interface, ...]) -> None:
        by_name: dict[str, Interface] = {}
        controlled: set[str] = set()
        observable: set[str] = set()
        for interface in interfaces:
            if interface.name in by_name:
                raise ValueError(f"Duplicate interface {interface.name!r}")
            by_name[interface.name] = interface
            if interface.mode == "control":
                controlled.add(interface.resource)
            elif interface.mode == "observe":
                observable.add(interface.resource)
            else:
                raise ValueError(f"Unknown access mode {interface.mode!r}")

        if not observable.issuperset(self.readers):
            raise ValueError("Readers require an observation interface")
        readers = {key: frozenset(ids) for key, ids in self.readers.items()}
        object.__setattr__(self, "by_name", MappingProxyType(by_name))
        object.__setattr__(self, "controlled", frozenset(controlled))
        object.__setattr__(self, "readers", MappingProxyType(readers))


@dataclass(frozen=True, slots=True)
class Cell:
    resources: ResourceMap
    ownership: Mapping[str, State]
    observation_requirements: Requirements | None = None

    def __post_init__(self) -> None:
        if self.ownership.keys() != self.resources.controlled:
            raise ValueError("Expected one ownership state per controlled resource")
        object.__setattr__(self, "ownership", MappingProxyType(dict(self.ownership)))


@dataclass(frozen=True, slots=True)
class ResourceDecision:
    cell: Cell
    resource: str | None
    outcome: str


def _resolve(cell: Cell, interface: str, mode: Mode) -> str | ResourceDecision:
    binding = cell.resources.by_name.get(interface)
    if binding is None:
        return ResourceDecision(cell, None, "unknown_interface")
    if binding.mode != mode:
        return ResourceDecision(cell, binding.resource, "wrong_mode")
    return binding.resource


def check_access(
    cell: Cell, interface: str, actor: str, mode: Mode
) -> ResourceDecision:
    resource = _resolve(cell, interface, mode)
    if isinstance(resource, ResourceDecision):
        return resource
    if mode == "observe":
        allowed = actor in cell.resources.readers.get(resource, ())
    else:
        state = cell.ownership[resource]
        allowed = isinstance(state, Owned) and state.owner == actor
    return ResourceDecision(cell, resource, "allowed" if allowed else "refused")


def _transition(cell: Cell, resource: str, event: Event) -> ResourceDecision:
    current = cell.ownership[resource]
    decision = step(current, event)
    if decision.state != current:
        cell = replace(cell, ownership={**cell.ownership, resource: decision.state})
    return ResourceDecision(cell, resource, decision.outcome)


def handoff(
    cell: Cell, interface: str, event: Revoke | RequestGrant
) -> ResourceDecision:
    resource = _resolve(cell, interface, "control")
    if isinstance(resource, ResourceDecision):
        return resource
    if not isinstance(event, (Revoke, RequestGrant)):
        raise TypeError("Handoff requires a revocation or grant request")
    return _transition(cell, resource, event)


def confirm_retirement(
    cell: Cell, session: str, resource: str, installed_generation: int
) -> ResourceDecision:
    if session != cell.resources.session:
        return ResourceDecision(cell, None, "wrong_session")
    if resource not in cell.ownership:
        return ResourceDecision(cell, None, "unknown_resource")
    return _transition(cell, resource, RetirementConfirmed(installed_generation))
