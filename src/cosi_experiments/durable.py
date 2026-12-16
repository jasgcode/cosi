import argparse
import json
from collections import Counter
from contextlib import nullcontext
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns, sleep

from cosi.execution.client import Message, executor
from cosi.kernel.actions import JointTarget
from cosi.kernel.observations import Frame, Job, Proposal, Snapshot, prepare
from cosi.supervisor import GroupedEvidence, Journal, Supervisor, read_journal
from cosi.supervisor.records import Event
from cosi.supervisor.replay import replay
from cosi_experiments.shared import MS, SECOND, SPACE, stats, wait_until
from cosi_experiments.stream_setup import CELL, LIMITS, SESSION, target


class TrialJournal(Journal):
    def __init__(self, path: Path, policy: GroupedEvidence | None):
        super().__init__(path, build="durable-trial-v2", policy=policy)
        self.commits = 0
        self.peak_pending = 0
        self.evidence_lags: list[int] = []
        self._dispatch_ns: int | None = None

    def append(self, event: Event, payload: Message) -> None:
        if event.operation == "dispatch":
            self._dispatch_ns = event.observed_ns
        super().append(event, payload)
        self.peak_pending = max(self.peak_pending, len(self._pending))

    def _commit(self) -> None:
        super()._commit()
        self.commits += 1
        if self._dispatch_ns is not None:
            self.evidence_lags.append(monotonic_ns() - self._dispatch_ns)
            self._dispatch_ns = None


def wait_for_cycle(scheduled: int, journal: Journal | None) -> None:
    if journal is not None:
        deadline = journal.flush_deadline_ns
        if deadline is not None and deadline < scheduled:
            wait_until(deadline)
            now = monotonic_ns()
            if now < scheduled:
                journal.flush_if_due(now)
    wait_until(scheduled)


def trial(
    binary: Path | None,
    path: Path | None,
    *,
    hz: int,
    count: int,
    grouped: bool = False,
) -> Message:
    period = SECOND // hz
    outcomes: Counter[str] = Counter()
    latencies: list[int] = []
    waits: list[int] = []
    releases: dict[int, int] = {}
    if grouped and path is None:
        raise ValueError("Grouping requires a journal")
    policy = GroupedEvidence(max_delay_ns=period) if grouped else None
    recorder = TrialJournal(path, policy) if path else None
    storage = recorder if recorder else nullcontext()
    with executor(binary, realtime=True) as send, storage as journal:
        if send(SESSION)["event"] != "opened":
            raise RuntimeError("Failed to open executor")
        supervisor = Supervisor(CELL, SPACE, LIMITS, journal=journal)
        client = supervisor.client("A")
        initial_commits = recorder.commits if recorder else 0
        origin = monotonic_ns() + 5 * MS
        for index in range(count):
            scheduled = origin + index * period
            wait_for_cycle(scheduled, journal)
            now = monotonic_ns()
            waits.append(now - scheduled)
            if now >= scheduled + period:
                outcomes["missed_period"] += 1
                continue
            frame = Frame("camera", index, scheduled, now, target(index * period))
            snap = Snapshot(
                index,
                "stream",
                "A",
                now,
                (frame,),
                scheduled + LIMITS.max_authorization_horizon_ns,
            )
            job = prepare(supervisor.cell, snap, SPACE, index)
            if not isinstance(job, Job):
                raise RuntimeError(job)
            action = JointTarget(SPACE, (frame.value, 0, 0), MS)
            proposal = Proposal(job, now, monotonic_ns(), action)
            before = monotonic_ns()
            reply = client.submit_proposal(str(index), proposal)
            latencies.append(monotonic_ns() - before)
            if reply.command_id is None:
                outcomes["submit_" + reply.outcome] += 1
                continue
            dispatch = supervisor.dispatch(reply.command_id)
            if dispatch.message is None:
                outcomes["dispatch_" + dispatch.outcome] += 1
                continue
            releases[reply.command_id] = scheduled
            receipt = supervisor.observe(send(dispatch.message))
            if receipt != "received":
                outcomes["receipt_" + receipt] += 1
        revoke_at = origin + count * period
        wait_for_cycle(revoke_at, journal)
        commits = recorder.commits - initial_commits if recorder else 0
        revoke_started = monotonic_ns()
        supervisor.revoke("A", successor="B")
        report = send(supervisor.retirement_request())
        invalidated = report["at_ns"]
        retirement = supervisor.observe(report)
        if retirement == "draining":
            sleep(0.010)
            retirement = supervisor.observe(send(supervisor.retirement_request()))
        if retirement != "confirmed":
            raise RuntimeError(retirement)
        log = send({"op": "inspect"})
    checked = 0
    if path:
        history = read_journal(path)
        checked = replay(history).checked
        if not history.closed or checked != len(supervisor.events):
            raise RuntimeError("Incomplete journal")
    ages = []
    for event in log["events"]:
        if event["event"] == "started":
            ages.append(event["at_ns"] - releases[event["id"]])
        else:
            outcomes[event["event"]] += 1
    if sum(outcomes.values()) > count or len(ages) != len(log["starts"]):
        raise RuntimeError("Inconsistent executor history")
    if sum(outcomes.values()) < count:
        outcomes["unresolved"] = count - sum(outcomes.values())
    evidence = recorder.evidence_lags if recorder else []
    return dict(
        mode="grouped" if grouped else "strict" if recorder else "memory",
        commits=commits,
        commits_per_attempt=commits / count,
        evidence_us=stats(evidence),
        evidence_count=len(evidence),
        peak_pending=recorder.peak_pending if recorder else 0,
        replayed=checked,
        scheduled_to_install_us=(invalidated - revoke_at) / 1000,
        backend="rust" if binary else "python",
        durable=path is not None,
        hz=hz,
        scheduled=count,
        released=len(releases),
        starts=len(ages),
        outcomes=dict(outcomes),
        submit_us=stats(latencies),
        age_us=stats(ages),
        wake_us=stats(waits),
        revoke_wait_us=(revoke_started - revoke_at) / 1000,
        revoke_to_install_us=(invalidated - revoke_started) / 1000,
        retirement=retirement,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hz", type=int, default=100)
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    if not 1 <= args.hz <= 1000 or args.count < 1 or args.repeats < 1:
        parser.error("Use 1–1000 Hz and positive counts")
    binary = Path("target/release/cosi-executor")
    configs = list(product((None, binary), ("memory", "strict", "grouped")))
    for run in range(args.repeats):
        for backend, mode in configs:
            with TemporaryDirectory(dir="target") as directory:
                path = Path(directory) / "trial.sqlite" if mode != "memory" else None
                result = trial(
                    backend,
                    path,
                    hz=args.hz,
                    count=args.count,
                    grouped=mode == "grouped",
                )
                print(json.dumps(dict(repeat=run + 1, **result)), flush=True)
        configs.reverse()


if __name__ == "__main__":
    main()
