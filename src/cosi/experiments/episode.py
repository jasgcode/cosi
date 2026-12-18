import argparse
import json
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path
from time import monotonic_ns
from uuid import uuid4

from cosi.execution.client import Message
from cosi.experiments.identity import RunIdentity, load_run, start_run
from cosi.kernel.authorization import uint, window_error
from cosi.kernel.observations import Frame, check_frame
from cosi.supervisor import read_journal
from cosi.supervisor.journal import History

MS = 1_000_000


@dataclass(frozen=True, slots=True)
class EpisodeDefinition:
    episode_id: str
    pair_id: str
    condition: str
    backend: str
    policies: dict[str, str]
    parameters: Message
    reference_rad: tuple[float, ...]
    initial_rad: float
    tolerance_rad: float
    cutoff_ns: int
    scorer: str = "mock-setpoint-v1"

    def __post_init__(self) -> None:
        if not all((self.episode_id, self.pair_id, self.condition, self.backend)):
            raise ValueError("Missing episode identity")
        if self.scorer != "mock-setpoint-v1" or not self.reference_rad:
            raise ValueError("Expected a sampled mock setpoint task")
        if self.cutoff_ns < self.horizon_ns or self.tolerance_rad < 0:
            raise ValueError("Invalid cutoff or tolerance")
        if not all(
            isfinite(x)
            for x in (*self.reference_rad, self.initial_rad, self.tolerance_rad)
        ):
            raise ValueError("Expected finite angles")

    @property
    def horizon_ns(self) -> int:
        return len(self.reference_rad) * MS


@dataclass(frozen=True, slots=True)
class EpisodeRecord:
    definition: EpisodeDefinition
    run: RunIdentity
    session: str
    history: History | None
    end_ns: int
    elapsed_wall_ns: int
    reason: str | None
    observer: tuple[Message, ...]
    starts: tuple[Message, ...] | None
    final: Frame | None

    @property
    def termination(self) -> str:
        if self.history is None:
            return "setup_failed"
        return "interrupted" if self.end_ns < self.definition.horizon_ns else "horizon"


def _write(path: Path, data: Message) -> None:
    with path.open("x") as output:
        json.dump(data, output, allow_nan=False)


def _check_measurement(frame: Frame) -> None:
    if frame.source != "joint" or check_frame(frame):
        raise ValueError("Invalid joint measurement")


def _measurement(data: Message | None) -> Frame | None:
    if data is None:
        return None
    try:
        frame = Frame(**data)
    except TypeError as error:
        raise ValueError("Malformed joint measurement") from error
    _check_measurement(frame)
    return frame


def _check_observer_time(at_ns: int, received_ns: int) -> None:
    if not uint(at_ns) or not uint(received_ns) or at_ns > received_ns:
        raise ValueError("Invalid observer time")


class EpisodeRecorder:
    def __init__(
        self,
        directory: Path,
        definition: EpisodeDefinition,
        *,
        run: RunIdentity | None = None,
    ):
        self._assigned_ns = monotonic_ns()
        self._definition = definition
        self._observer: list[Message] = []
        self._final: Frame | None = None
        if run is None:
            run = (
                start_run(directory.parent.parent)
                if directory.parent.name in ("episodes", "retries")
                else RunIdentity(uuid4().hex, None)
            )
        assignment = asdict(definition)
        self.session = run.session(assignment)
        directory.mkdir()
        self.journal_path = directory / "decisions.sqlite"
        self._path = directory / "evidence.json"
        _write(directory / "assignment.json", dict(assignment, run=asdict(run)))

    def observe(self, report: Message, *, received_ns: int) -> None:
        _check_observer_time(report["at_ns"], received_ns)
        self._observer.append(dict(report, received_ns=received_ns))

    def capture_final(self, frame: Frame) -> None:
        _check_measurement(frame)
        if (
            frame.captured_ns == self._definition.horizon_ns
            and frame.received_ns <= self._definition.cutoff_ns
            and self._final is None
        ):
            self._final = frame

    def setup_failed(self, reason: str) -> None:
        if not reason or self.journal_path.exists():
            raise ValueError("Expected a failure before opening the journal")
        self._close(0, None, reason, initialized=False)

    def finish(
        self, end_ns: int, starts: list[Message] | None, *, reason: str | None = None
    ) -> None:
        if not 0 <= end_ns <= self._definition.horizon_ns:
            raise ValueError("End outside scoring window")
        if end_ns < self._definition.horizon_ns and not reason:
            raise ValueError("Missing interruption reason")
        self._close(end_ns, starts, reason, initialized=True)

    def _close(
        self,
        end_ns: int,
        starts: list[Message] | None,
        reason: str | None,
        *,
        initialized: bool,
    ) -> None:
        _write(
            self._path,
            dict(
                episode_id=self._definition.episode_id,
                session=self.session,
                initialized=initialized,
                end_ns=end_ns,
                elapsed_wall_ns=monotonic_ns() - self._assigned_ns,
                reason=reason,
                observer=self._observer,
                starts=starts,
                final=asdict(self._final) if self._final else None,
            ),
        )


def read_episode(directory: Path, *, run: RunIdentity | None = None) -> EpisodeRecord:
    assignment = json.loads((directory / "assignment.json").read_text())
    identity = assignment.pop("run", None)
    if not isinstance(identity, dict):
        raise ValueError(
            "Missing episode identity. Legacy evidence cannot be verified."
        )
    if run is None:
        if directory.parent.name in ("episodes", "retries"):
            run = load_run(directory.parent.parent)
        else:
            run = RunIdentity(**identity)
    if run.plan_id is not None and directory.name != assignment["episode_id"]:
        raise ValueError("Assignment belongs to another episode directory")
    if identity != asdict(run):
        raise ValueError("Assignment belongs to another run")
    session = run.session(assignment)
    assignment["reference_rad"] = tuple(assignment["reference_rad"])
    definition = EpisodeDefinition(**assignment)
    data = json.loads((directory / "evidence.json").read_text())
    if data["episode_id"] != definition.episode_id or data.get("session") != session:
        raise ValueError("Evidence belongs to another episode")
    journal = directory / "decisions.sqlite"
    if data["initialized"] is not journal.is_file():
        raise ValueError("Episode initialization conflicts with journal presence")
    history = None
    if data["initialized"]:
        history = read_journal(journal)
        if not history.closed or history.config["session"] != session:
            raise ValueError("Expected a closed journal for this episode")
    return EpisodeRecord(
        definition,
        run,
        session,
        history,
        data["end_ns"],
        data["elapsed_wall_ns"],
        data["reason"],
        tuple(data["observer"]),
        tuple(data["starts"]) if data["starts"] is not None else None,
        _measurement(data["final"]),
    )


@dataclass(frozen=True, slots=True)
class EpisodeResult:
    termination: str
    task: str
    handoff: str
    start_ids: tuple[int, ...]
    deadline_misses: int
    tracking_mae_rad: float | None
    tracking_gap: str | None
    handoff_to_start_ns: int | None
    input_ages_ns: tuple[int, ...]


def _task(record: EpisodeRecord) -> str:
    frame = record.final
    if frame is not None:
        _check_measurement(frame)
    task = record.definition
    if (
        record.termination != "horizon"
        or frame is None
        or frame.captured_ns != task.horizon_ns
        or frame.received_ns > task.cutoff_ns
    ):
        return "unknown"
    error = abs(frame.value - task.reference_rad[-1])
    return "success" if error <= task.tolerance_rad else "failure"


def _tracking_error(
    task: EpisodeDefinition, starts: tuple[Message, ...], times: dict[int, int]
) -> float:
    position = task.initial_rad
    index = 0
    error = 0.0
    for tick, reference in enumerate(task.reference_rad):
        while index < len(starts) and times[starts[index]["id"]] <= tick * MS:
            position = starts[index]["positions_rad"][0]
            index += 1
        error += abs(position - reference)
    return error / len(task.reference_rad)


def _handoff(
    events: list[Message], starts: tuple[Message, ...], times: dict[int, int]
) -> tuple[str, int | None]:
    revoke = next(
        (e for e in events if e["operation"] == "revoke" and e["outcome"] == "revoked"),
        None,
    )
    if revoke is None:
        return "inapplicable", None
    successor = revoke["successor"]
    if not any(
        e["operation"] == "grant"
        and e["outcome"] == "granted"
        and e["actor"] == successor
        and e["sequence"] > revoke["sequence"]
        and not e["retry"]
        for e in events
    ):
        return "blocked", None
    first = next((s for s in starts if s["owner"] == successor), None)
    if first is None or first["id"] not in times:
        return "granted", None
    return "granted", times[first["id"]] - revoke["observed_ns"]


def _start_times(
    record: EpisodeRecord,
    ids: tuple[int, ...],
    events: list[Message],
    approved: dict[int, Message],
) -> tuple[dict[int, int], str | None]:
    releases = {
        row["command_id"]: row["observed_ns"]
        for row in events
        if row["operation"] == "dispatch" and row["outcome"] == "dispatched"
    }
    times: dict[int, int] = {}
    for report in record.observer:
        _check_observer_time(report["at_ns"], report["received_ns"])
        if (
            report["event"] != "started"
            or report["received_ns"] > record.definition.cutoff_ns
        ):
            continue
        key, at = report["id"], report["at_ns"]
        if not uint(key) or key not in approved or key not in releases:
            raise ValueError("Invalid start without an approved and dispatched command")
        command = approved[key]
        if (
            at > record.end_ns
            or at < max(command["issued_ns"], command["not_before_ns"], releases[key])
            or window_error(at, command["expires_ns"], command["hold_ns"])
        ):
            raise ValueError("Invalid start time")
        if key in times and times[key] != at:
            raise ValueError("Conflicting start times")
        times[key] = at

    if record.termination != "horizon":
        return times, record.termination
    if record.starts is None:
        return times, "start_history_missing"
    if any(key not in times for key in ids):
        return times, "start_time_missing"
    ordered = [times[key] for key in ids]
    if set(times) != set(ids) or len(times) != len(ids) or ordered != sorted(ordered):
        return {}, "start_history_mismatch"
    return times, None


def _deadline_misses(events: list[Message]) -> int:
    reasons = {
        "expired",
        "insufficient_time",
        "insufficient_reserve",
        "overrun",
        "stale",
    }
    return len(
        {
            row["command_id"]
            if row["command_id"] is not None
            else (row["actor"], row["request_id"])
            for row in events
            if not row["retry"]
            and row["outcome"] in reasons
            and (
                row["operation"] in ("submit", "proposal", "dispatch")
                or row["operation"] == row["outcome"]
            )
        }
    )


def _capture_time(row: Message) -> int:
    proposal = row["input"]
    snapshot = proposal["job"]["snapshot"]
    frames = [Frame(**data) for data in snapshot["frames"]]
    selected = snapshot["selected_ns"]
    started, finished = proposal["started_ns"], proposal["finished_ns"]
    if (
        not frames
        or not all(map(uint, (selected, started, finished)))
        or not selected <= started <= finished <= row["observed_ns"]
        or any(check_frame(frame) or frame.received_ns > selected for frame in frames)
    ):
        raise ValueError("Invalid input timing")
    return max(frame.captured_ns for frame in frames)


def score(record: EpisodeRecord) -> EpisodeResult:
    task = record.definition
    if record.session != record.run.session(asdict(task)):
        raise ValueError("Episode identity does not match the assignment")
    if (
        not uint(record.end_ns)
        or record.end_ns > task.horizon_ns
        or not uint(record.elapsed_wall_ns)
        or (record.end_ns < task.horizon_ns and not record.reason)
        or (
            record.history is None
            and (
                record.end_ns != 0
                or record.starts is not None
                or record.final is not None
                or record.observer
            )
        )
    ):
        raise ValueError("Invalid episode duration")
    if record.history and (
        not record.history.closed or record.history.config["session"] != record.session
    ):
        raise ValueError("Expected a closed journal for this episode")
    rows = record.history.events if record.history else ()
    events = [row for row in rows if row["observed_ns"] <= task.cutoff_ns]
    starts = record.starts or ()
    approved = {
        row["command_id"]: row["command"] for row in events if row.get("command")
    }
    if any(
        not uint(cmd["id"])
        or cmd["session"] != record.session
        or approved.get(cmd["id"]) != cmd
        for cmd in starts
    ):
        raise ValueError("Executor start does not match this episode's approval")
    ids = tuple(cmd["id"] for cmd in starts)
    times, gap = _start_times(record, ids, events, approved)
    captures = {
        row["command_id"]: _capture_time(row)
        for row in events
        if row["operation"] == "proposal"
        and row["outcome"] == "approved"
        and not row["retry"]
    }
    ages = tuple(
        times[key] - captures[key] for key in ids if key in captures and key in times
    )
    handoff, wait = _handoff(events, starts, times)
    return EpisodeResult(
        termination=record.termination,
        task=_task(record),
        handoff=handoff,
        start_ids=ids,
        deadline_misses=_deadline_misses(events),
        tracking_mae_rad=None if gap else _tracking_error(task, starts, times),
        tracking_gap=gap,
        handoff_to_start_ns=wait,
        input_ages_ns=ages,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Rescore one saved mock episode")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    record = read_episode(args.directory)
    result = score(record)
    print(
        json.dumps(
            dict(episode_id=record.definition.episode_id, **asdict(result)),
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
