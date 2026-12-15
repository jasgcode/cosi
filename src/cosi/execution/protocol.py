from typing import Any

from cosi.kernel.actions import JointSpace
from cosi.kernel.authorization import AuthorizedCommand, ExecutionLimits, cancel_check
from cosi.kernel.resources import Cell


def open_session(
    session: str,
    generation: int,
    space: JointSpace,
    limits: ExecutionLimits,
    *,
    preempt_latency_ns: int = 0,
    watchdog_timeout_ns: int = 0,
) -> dict[str, Any]:
    if limits.max_hold_ns > space.max_hold_ns:
        raise ValueError("Hold cap exceeds action space")
    return dict(
        op="open",
        watchdog_timeout_ns=watchdog_timeout_ns,
        preempt_latency_ns=preempt_latency_ns,
        session=session,
        resource=space.resource,
        generation=generation,
        space=space.id,
        limits_rad=space.limits_rad,
        max_hold_ns=limits.max_hold_ns,
        execution_reserve_ns=limits.execution_reserve_ns,
        max_authorization_horizon_ns=limits.max_authorization_horizon_ns,
    )


def heartbeat(
    session: str, resource: str, generation: int, sequence: int, issued_ns: int
) -> dict[str, Any]:
    return dict(
        op="heartbeat",
        session=session,
        resource=resource,
        generation=generation,
        sequence=sequence,
        issued_ns=issued_ns,
    )


def encode(command: AuthorizedCommand) -> dict[str, Any]:
    return dict(
        id=command.id,
        session=command.session,
        owner=command.owner,
        generation=command.generation,
        resource=command.action.space.resource,
        space=command.action.space.id,
        positions_rad=list(command.action.positions_rad),
        hold_ns=command.action.hold_ns,
        issued_ns=command.issued_ns,
        not_before_ns=command.not_before_ns,
        expires_ns=command.expires_ns,
    )


def cancel_request(
    cell: Cell, actor: str, command: AuthorizedCommand
) -> dict[str, Any] | str:
    decision = cancel_check(cell, actor, command)
    if decision != "ready":
        return decision
    return dict(
        op="cancel",
        session=command.session,
        resource=command.action.space.resource,
        generation=command.generation,
        id=command.id,
    )


class Evidence:
    def __init__(self) -> None:
        self._execution: dict[int, str] = {}

    def observe(self, report: dict[str, Any]) -> None:
        match report:
            case {"event": "controller_unknown", "id": key}:
                if self.execution(key) in ("started", "cancelling"):
                    self._execution[key] = "unknown"
            case {"event": "cancelled_before_start", "id": key}:
                self._execution.setdefault(key, "cancelled_before_start")
            case {"event": ("started" | "already_running"), "id": key}:
                self._execution.setdefault(key, "started")
            case {"event": "cancelling", "id": key}:
                if self.execution(key) in ("unknown", "started"):
                    self._execution[key] = "cancelling"
            case {
                "event": ("completed" | "overrun" | "preempted") as outcome,
                "id": key,
            }:
                self._execution[key] = outcome

    def execution(self, command_id: int) -> str:
        return self._execution.get(command_id, "unknown")
