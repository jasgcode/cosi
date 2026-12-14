from dataclasses import dataclass

from cosi.kernel.actions import JointSpace, JointTarget, check_action
from cosi.kernel.resources import Cell
from cosi.kernel.step import Owned


def uint(n: object) -> bool:
    return type(n) is int and 0 <= n < 2**64


def window_error(start_ns: int, expires_ns: int, hold_ns: int) -> str | None:
    if start_ns >= expires_ns:
        return "expired"
    if hold_ns > expires_ns - start_ns:
        return "insufficient_time"
    return None


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    max_hold_ns: int
    max_authorization_horizon_ns: int
    execution_reserve_ns: int = 0

    def __post_init__(self) -> None:
        if not (
            uint(self.max_hold_ns)
            and uint(self.max_authorization_horizon_ns)
            and uint(self.execution_reserve_ns)
            and self.execution_reserve_ns
            < self.max_hold_ns
            <= self.max_authorization_horizon_ns
        ):
            raise ValueError(
                "Expected 0 <= reserve < hold cap <= authorization horizon"
            )

    def check(
        self,
        issued_ns: int,
        not_before_ns: int,
        expires_ns: int,
        hold_ns: int,
        now_ns: int,
    ) -> str | None:
        if issued_ns > now_ns or issued_ns > not_before_ns:
            return "invalid_issuance"
        if hold_ns > self.max_hold_ns:
            return "invalid_target"
        if expires_ns - issued_ns > self.max_authorization_horizon_ns:
            return "horizon_exceeded"
        earliest = max(now_ns, not_before_ns)
        if error := window_error(earliest, expires_ns, hold_ns):
            return error
        if (
            self.execution_reserve_ns
            > min(self.max_hold_ns, expires_ns - earliest) - hold_ns
        ):
            return "insufficient_reserve"
        return None


@dataclass(frozen=True, slots=True)
class AuthorizedCommand:
    id: int
    session: str
    owner: str
    generation: int
    action: JointTarget
    issued_ns: int
    not_before_ns: int
    expires_ns: int


def authorize(
    cell: Cell,
    actor: str,
    action: JointTarget,
    space: JointSpace,
    limits: ExecutionLimits,
    *,
    command_id: int,
    now_ns: int,
    expires_ns: int,
) -> AuthorizedCommand | str:
    if not all(map(uint, (command_id, now_ns, expires_ns))):
        return "invalid_command"
    access = check_action(cell, actor, action, space)
    if access.outcome != "allowed":
        return access.outcome
    state = cell.ownership[space.resource]
    if not isinstance(state, Owned):
        return "refused"
    if not uint(state.generation) or not actor or not cell.resources.session:
        return "invalid_command"
    error = limits.check(now_ns, now_ns, expires_ns, action.hold_ns, now_ns)
    if error:
        return error
    return AuthorizedCommand(
        command_id,
        cell.resources.session,
        actor,
        state.generation,
        action,
        now_ns,
        now_ns,
        expires_ns,
    )


def cancel_check(cell: Cell, actor: str, command: AuthorizedCommand) -> str:
    if actor != command.owner:
        return "refused"
    if cell.resources.session != command.session:
        return "wrong_session"
    if cell.ownership.get(command.action.space.resource) != Owned(
        actor, command.generation
    ):
        return "revoked"
    return "ready"


def dispatch_check(
    cell: Cell,
    command: AuthorizedCommand,
    space: JointSpace,
    now_ns: int,
    limits: ExecutionLimits,
) -> str:
    if not uint(now_ns):
        return "invalid_command"
    if command.session != cell.resources.session:
        return "wrong_session"
    if cell.ownership.get(space.resource) != Owned(command.owner, command.generation):
        return "revoked"
    access = check_action(cell, command.owner, command.action, space)
    if access.outcome != "allowed":
        return access.outcome
    if now_ns < command.not_before_ns:
        return "too_early"
    return (
        limits.check(
            command.issued_ns,
            command.not_before_ns,
            command.expires_ns,
            command.action.hold_ns,
            now_ns,
        )
        or "ready"
    )
