import argparse
from dataclasses import asdict, dataclass
from math import inf, nan
from pathlib import Path

from cosi.execution.client import Message
from cosi.execution.protocol import encode
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.observations import Frame, Job, Proposal, Requirements, Snapshot
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned, Transferring
from cosi.supervisor.journal import History, JournalError, read_journal, validate
from cosi.supervisor.session import Supervisor


class Divergence(RuntimeError):
    def __init__(self, sequence: int, field: str, expected: object, actual: object):
        self.sequence = sequence
        super().__init__(
            f"Event {sequence} {field} expected {expected!r}, got {actual!r}"
        )


@dataclass(frozen=True, slots=True)
class ReplayResult:
    checked: int
    closed: bool
    recorded_build: str


def _initial_cell(config: Message) -> Cell:
    resources = ResourceMap(
        config["session"],
        tuple(Interface(**binding) for binding in config["interfaces"]),
        {key: frozenset(actors) for key, actors in config["readers"].items()},
    )
    requirements = config.get("observation_requirements")
    return Cell(
        resources,
        {
            resource: Owned(**state) if "owner" in state else Transferring(**state)
            for resource, state in config["ownership"].items()
        },
        observation_requirements=Requirements(**requirements)
        if requirements is not None
        else None,
    )


def _target(data: Message) -> JointTarget:
    return JointTarget(
        JointSpace(**data["space"]), tuple(data["positions_rad"]), data["hold_ns"]
    )


def _frame(data: Message) -> Frame:
    value = data["value"]
    if isinstance(value, dict) and value.keys() == {"nonfinite"}:
        number = {"nan": nan, "inf": inf, "-inf": -inf}[value["nonfinite"]]
        data = data.copy()
        data["value"] = number
    return Frame(**data)


def _proposal(data: Message) -> Proposal:
    source = data["job"]
    snapshot = source["snapshot"]
    frames = tuple(_frame(frame) for frame in snapshot["frames"])
    job = Job(
        source["id"],
        Snapshot(
            snapshot["id"],
            snapshot["session"],
            snapshot["actor"],
            snapshot["selected_ns"],
            frames,
            snapshot["fresh_until_ns"],
        ),
        JointSpace(**source["space"]),
        source["generation"],
    )
    return Proposal(
        job, data["started_ns"], data["finished_ns"], _target(data["action"])
    )


def _apply(supervisor: Supervisor, row: Message) -> None:
    if "report" in row:
        supervisor.observe(row["report"])
        return
    match row["operation"]:
        case "revoke":
            supervisor.revoke(row["actor"], successor=row["successor"])
        case "dispatch":
            supervisor.dispatch(row["command_id"])
        case "grant":
            supervisor.client(row["actor"]).request_control(row["request_id"])
        case "submit":
            data = row["input"]
            supervisor.client(row["actor"]).submit(
                row["request_id"],
                _target(data["action"]),
                expires_ns=data["expires_ns"],
            )
        case "proposal":
            supervisor.client(row["actor"]).submit_proposal(
                row["request_id"], _proposal(row["input"])
            )
        case _:
            raise JournalError("Unsupported event")


def replay(history: History) -> ReplayResult:
    validate(history)
    config = history.config
    now = 0
    sequence = 0
    try:
        supervisor = Supervisor(
            _initial_cell(config),
            JointSpace(**config["space"]),
            ExecutionLimits(**config["limits"]),
            clock=lambda: now,
            first_command_id=config["first_command_id"],
        )
        for row in history.events:
            sequence = row["sequence"]
            now = row["observed_ns"]
            _apply(supervisor, row)
            event = supervisor._events[-1]
            for field, actual in asdict(event).items():
                if row[field] != actual:
                    raise Divergence(sequence, field, row[field], actual)
            if (
                event.outcome == "approved"
                and not event.retry
                and event.command_id is not None
            ):
                command = encode(supervisor._commands[event.command_id])
                if command != row["command"]:
                    raise Divergence(sequence, "command", row["command"], command)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise JournalError(f"Invalid replay input at event {sequence}") from error
    return ReplayResult(sequence, history.closed, config["build"])


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare recorded decisions offline")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        result = replay(read_journal(args.path))
    except (JournalError, Divergence) as error:
        parser.exit(1, f"{error}\n")
    state = "closed" if result.closed else "open or interrupted"
    print(
        f"{result.checked} events matched ({state}, recorded build {result.recorded_build})"
    )


if __name__ == "__main__":
    main()
