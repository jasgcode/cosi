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
from cosi.supervisor import Journal, Supervisor, read_journal
from cosi_experiments.shared import MS, SECOND, SPACE, stats, wait_until
from cosi_experiments.stream_setup import CELL, LIMITS, SESSION, target


def trial(binary: Path | None, path: Path | None, *, hz: int, count: int) -> Message:
    period = SECOND // hz
    outcomes: Counter[str] = Counter()
    latencies: list[int] = []
    waits: list[int] = []
    releases: dict[int, int] = {}
    storage = Journal(path, build="durable-trial-v1") if path else nullcontext()
    with executor(binary, realtime=True) as send, storage as journal:
        if send(SESSION)["event"] != "opened":
            raise RuntimeError("Failed to open executor")
        supervisor = Supervisor(CELL, SPACE, LIMITS, journal=journal)
        client = supervisor.client("A")
        origin = monotonic_ns() + 5 * MS
        for index in range(count):
            scheduled = origin + index * period
            wait_until(scheduled)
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
        wait_until(revoke_at)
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
    if path:
        history = read_journal(path)
        if not history.closed or len(history.events) != len(supervisor.events):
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
    return dict(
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
    configs = list(product((None, binary), (False, True)))
    for run in range(args.repeats):
        for backend, durable in configs:
            with TemporaryDirectory(dir="target") as directory:
                path = Path(directory) / "trial.sqlite" if durable else None
                result = trial(backend, path, hz=args.hz, count=args.count)
                print(json.dumps(dict(repeat=run + 1, **result)), flush=True)
        configs.reverse()


if __name__ == "__main__":
    main()
