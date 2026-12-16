from itertools import pairwise
from time import monotonic_ns, thread_time_ns

from cosi.execution.client import Message
from cosi.kernel.authorization import AuthorizedCommand
from cosi.kernel.resources import Cell
from cosi.supervisor import Supervisor
from cosi.supervisor.records import Reply
from cosi.supervisor.session import RequestInput
from cosi_experiments.shared import stats

type Stamp = tuple[int, int]
PHASES = ("decision", "encoding", "transaction", "commit", "publication")


def stamp() -> Stamp:
    return monotonic_ns(), thread_time_ns()


class TrialSupervisor(Supervisor):
    decided: Stamp

    def _decide(
        self, actor: str, content: RequestInput, now: int
    ) -> tuple[Reply, Cell, AuthorizedCommand | None]:
        result = super()._decide(actor, content, now)
        self.decided = stamp()
        return result


def breakdown(marks: list[Stamp]) -> dict[str, int]:
    values = {}
    for label, (start, end) in zip(PHASES, pairwise(marks), strict=True):
        values[label + "_ns"] = end[0] - start[0]
        values[label + "_cpu_ns"] = end[1] - start[1]
    values["submission_ns"] = marks[-1][0] - marks[0][0]
    values["submission_cpu_ns"] = marks[-1][1] - marks[0][1]
    return values


def streak(outcomes: list[str]) -> int:
    longest = current = 0
    for outcome in outcomes:
        current = 0 if outcome == "completed" else current + 1
        longest = max(longest, current)
    return longest


def phase_stats(rows: list[Message]) -> Message:
    summary = {}
    for phase in (*PHASES, "submission", "dispatch", "remaining_budget"):
        for suffix in ("", "_cpu"):
            key = phase + suffix
            values = [row[key + "_ns"] for row in rows if key + "_ns" in row]
            if values:
                summary[key + "_us"] = stats(values)
                summary[key + "_us"]["p95"] = (
                    sorted(values)[(len(values) * 95 - 1) // 100] / 1000
                )
    return summary
