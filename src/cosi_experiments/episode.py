import argparse
import json
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path
from time import monotonic_ns

from cosi.execution.client import Message
from cosi.kernel.observations import Frame, check_frame
from cosi.supervisor import read_journal
from cosi.supervisor.journal import History
from cosi_experiments.shared import MS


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


class EpisodeRecorder:
    def __init__(self, directory: Path, definition: EpisodeDefinition):
        self._assigned_ns = monotonic_ns()
        self._definition = definition
        self._observer: list[Message] = []
        self._final: Frame | None = None
        directory.mkdir()
        self.journal_path = directory / "decisions.sqlite"
        self._path = directory / "evidence.json"
        _write(directory / "assignment.json", asdict(definition))

    def observe(self, report: Message, *, received_ns: int) -> None:
        if not 0 <= report["at_ns"] <= received_ns:
            raise ValueError("Invalid observer time")
        self._observer.append(dict(report, received_ns=received_ns))

    def capture_final(self, frame: Frame) -> None:
        if check_frame(frame) or frame.source != "joint":
            raise ValueError("Invalid joint measurement")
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
                initialized=initialized,
                end_ns=end_ns,
                elapsed_wall_ns=monotonic_ns() - self._assigned_ns,
                reason=reason,
                observer=self._observer,
                starts=starts,
                final=asdict(self._final) if self._final else None,
            ),
        )


def read_episode(directory: Path) -> EpisodeRecord:
    assignment = json.loads((directory / "assignment.json").read_text())
    assignment["reference_rad"] = tuple(assignment["reference_rad"])
    definition = EpisodeDefinition(**assignment)
    data = json.loads((directory / "evidence.json").read_text())
    if data["episode_id"] != definition.episode_id:
        raise ValueError("Evidence belongs to another episode")
    history = None
    if data["initialized"]:
        history = read_journal(directory / "decisions.sqlite")
        if not history.closed or history.config["session"] != definition.episode_id:
            raise ValueError("Expected a closed journal for this episode")
    return EpisodeRecord(
        definition,
        history,
        data["end_ns"],
        data["elapsed_wall_ns"],
        data["reason"],
        tuple(data["observer"]),
        tuple(data["starts"]) if data["starts"] is not None else None,
        Frame(**data["final"]) if data["final"] else None,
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
    record: EpisodeRecord, ids: tuple[int, ...]
) -> tuple[dict[int, int], str | None]:
    times: dict[int, int] = {}
    for report in record.observer:
        if (
            report["event"] != "started"
            or report["received_ns"] > record.definition.cutoff_ns
        ):
            continue
        key, at = report["id"], report["at_ns"]
        if not 0 <= at <= min(record.end_ns, report["received_ns"]):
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


def score(record: EpisodeRecord) -> EpisodeResult:
    task = record.definition
    rows = record.history.events if record.history else ()
    events = [row for row in rows if row["observed_ns"] <= task.cutoff_ns]
    starts = record.starts or ()
    approved = {
        row["command_id"]: row["command"] for row in events if row.get("command")
    }
    if any(
        cmd["session"] != task.episode_id or approved.get(cmd["id"]) != cmd
        for cmd in starts
    ):
        raise ValueError("Executor start does not match this episode's approval")
    ids = tuple(cmd["id"] for cmd in starts)
    times, gap = _start_times(record, ids)
    captures = {
        row["command_id"]: max(
            f["captured_ns"] for f in row["input"]["job"]["snapshot"]["frames"]
        )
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
