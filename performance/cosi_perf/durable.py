import argparse
import json
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from itertools import pairwise, product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns, sleep

from cosi.execution.client import Exchange, Message, executor
from cosi.kernel.actions import JointTarget
from cosi.kernel.observations import (
    Frame,
    Job,
    Proposal,
    Requirements,
    Snapshot,
    prepare,
)
from cosi.supervisor import GroupedEvidence, Journal, read_journal
from cosi.supervisor.records import Event
from cosi.supervisor.replay import replay
from cosi.supervisor.session import Client
from cosi_perf.shared import MS, SECOND, SPACE, stats, wait_until
from cosi_perf.storage_load import Load
from cosi_perf.stream_setup import CELL, LIMITS, SESSION, target
from cosi_perf.timing import (
    Stamp,
    TrialSupervisor,
    breakdown,
    phase_stats,
    stamp,
    streak,
)


class TrialJournal(Journal):
    transaction_begin: Stamp
    commit_begin: Stamp
    commit_end: Stamp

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

    def _write(
        self, statement: str | None = None, params: tuple[object, ...] = ()
    ) -> None:
        self.transaction_begin = stamp()
        super()._write(statement, params)

    def _commit(self) -> None:
        self.commit_begin = stamp()
        super()._commit()
        self.commit_end = stamp()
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


def submit(
    row: Message,
    proposal: Proposal,
    supervisor: TrialSupervisor,
    client: Client,
    recorder: TrialJournal | None,
    send: Exchange,
) -> None:
    before = stamp()
    reply = client.submit_proposal(str(row["index"]), proposal)
    submitted = stamp()
    row["submit_ns"] = submitted[0] - before[0]
    if reply.command_id is None:
        row["outcome"] = "submit_" + reply.outcome
        return
    marks = (
        [
            before,
            supervisor.decided,
            recorder.transaction_begin,
            recorder.commit_begin,
            recorder.commit_end,
            submitted,
        ]
        if recorder
        else None
    )
    dispatch_begin = stamp()
    dispatch = supervisor.dispatch(reply.command_id)
    sent = stamp()
    if dispatch.message is None:
        row["outcome"] = "dispatch_" + dispatch.outcome
    else:
        row["released"] = True
        receipt = supervisor.observe(send(dispatch.message))
        if receipt != "received":
            row["outcome"] = "receipt_" + receipt
    row.update(
        command_id=reply.command_id,
        dispatch_begin_ns=dispatch_begin[0],
        dispatch_ns=sent[0] - dispatch_begin[0],
        dispatch_cpu_ns=sent[1] - dispatch_begin[1],
        remaining_budget_ns=proposal.job.snapshot.fresh_until_ns
        - proposal.action.hold_ns
        - submitted[0],
    )
    if marks:
        row.update(breakdown(marks), commit_end_ns=marks[-2][0])
    else:
        row.update(
            submission_ns=row["submit_ns"],
            submission_cpu_ns=submitted[1] - before[1],
        )


def score(rows: list[Message], log: Message) -> Message:
    releases = {row["command_id"]: row for row in rows if row.get("released")}
    starts = []
    ages = []
    for event in log["events"]:
        row = releases[event["id"]]
        if event["event"] == "started":
            starts.append(event["at_ns"])
            row["age_ns"] = event["at_ns"] - row["scheduled_ns"]
            ages.append(row["age_ns"])
        else:
            if row["outcome"] != "unresolved":
                raise RuntimeError("Duplicate outcome")
            row["outcome"] = event["event"]
    if len(ages) != len(log["starts"]):
        raise RuntimeError("Inconsistent executor history")
    gaps = [b - a for a, b in pairwise(starts)]
    return dict(
        released=len(releases),
        starts=len(ages),
        age_us=stats(ages),
        max_start_gap_us=max(gaps) / 1000 if gaps else None,
    )


def trial(
    binary: Path | None,
    path: Path | None,
    *,
    hz: int,
    count: int,
    grouped: bool = False,
    load: Load | None = None,
    offset_us: int = 0,
    samples: bool = False,
) -> Message:
    period = SECOND // hz
    rows: list[Message] = [dict(index=i, outcome="unresolved") for i in range(count)]
    if grouped and path is None:
        raise ValueError("Grouping requires a journal")
    policy = GroupedEvidence(max_delay_ns=period) if grouped else None
    recorder = TrialJournal(path, policy) if path else None
    storage = recorder if recorder else nullcontext()
    with executor(binary, realtime=True) as send, storage as journal:
        if send(SESSION)["event"] != "opened":
            raise RuntimeError("Failed to open executor")
        requirements = Requirements(("camera",), LIMITS.max_authorization_horizon_ns, 0)
        cell = replace(CELL, observation_requirements=requirements)
        supervisor = TrialSupervisor(cell, SPACE, LIMITS, journal=journal)
        client = supervisor.client("A")
        initial_commits = recorder.commits if recorder else 0
        with load or nullcontext():
            origin = monotonic_ns() + 5 * MS + offset_us * 1000
            for index in range(count):
                scheduled = origin + index * period
                wait_for_cycle(scheduled, journal)
                now = monotonic_ns()
                row = rows[index]
                row["scheduled_ns"] = scheduled
                row["wake_ns"] = now - scheduled
                if now >= scheduled + period:
                    row["outcome"] = "missed_period"
                    continue
                frame = Frame("camera", index, scheduled, now, target(index * period))
                snap = Snapshot(
                    index,
                    "stream",
                    "A",
                    now,
                    (frame,),
                    scheduled + requirements.max_age_ns,
                )
                job = prepare(supervisor.cell, snap, SPACE, index)
                if job == "stale":
                    row["outcome"] = job
                    continue
                if not isinstance(job, Job):
                    raise RuntimeError(job)
                action = JointTarget(SPACE, (frame.value, 0, 0), MS)
                proposal = Proposal(job, now, monotonic_ns(), action)
                submit(row, proposal, supervisor, client, recorder, send)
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
    observed = score(rows, log)
    outcomes = [row["outcome"] for row in rows]
    evidence = recorder.evidence_lags if recorder else []
    return dict(
        offset_us=offset_us,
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
        **observed,
        outcomes=dict(Counter(outcomes)),
        max_consecutive_misses=streak(outcomes),
        phases=phase_stats(rows),
        **({"samples": rows} if samples else {}),
        submit_us=stats([r["submit_ns"] for r in rows if "submit_ns" in r]),
        wake_us=stats([r["wake_ns"] for r in rows]),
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
