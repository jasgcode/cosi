import argparse
import json
import os
from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic_ns, sleep

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import encode, open_session
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import AuthorizedCommand, authorize, dispatch_check
from cosi.kernel.resources import (
    Cell,
    Interface,
    ResourceMap,
    confirm_retirement,
    handoff,
)
from cosi.kernel.step import Owned, RequestGrant, Revoke

MS = 1_000_000
SECOND = 1_000 * MS
SPACE = JointSpace(
    "arm.absolute.v1",
    "joint_position",
    "arm",
    ("shoulder", "elbow", "wrist"),
    ((-1, 1), (-1.5, 1.5), (-2, 2)),
    20 * MS,
)
CELL = Cell(
    ResourceMap("load", (Interface(SPACE.interface, "arm", "control"),), {}),
    {"arm": Owned("A", 7)},
)


@contextmanager
def worker(
    binary: Path | None, cpus: list[int] | None, tight_timers: bool = False
) -> Generator[Exchange]:
    original = os.sched_getaffinity(0)
    slack = Path("/proc/self/timerslack_ns")
    default = slack.read_text().strip() if tight_timers else None
    try:
        if cpus:
            os.sched_setaffinity(0, {cpus[1]})
        if default is not None:
            slack.write_text("1")
        with executor(binary, realtime=True) as send:
            if default is not None:
                slack.write_text(default)
            os.sched_setaffinity(0, {cpus[0]} if cpus else original)
            if send(open_session("load", 7, SPACE)) != {"event": "opened"}:
                raise RuntimeError("Executor did not open")
            yield send
    finally:
        os.sched_setaffinity(0, original)
        if default is not None:
            slack.write_text(default)


def wait_until(t: int) -> None:
    remaining = t - monotonic_ns()
    if remaining > 200_000:
        sleep((remaining - 150_000) / SECOND)
    while monotonic_ns() < t:
        pass


def stats(values: list[int]) -> dict[str, float]:
    if not values:
        return {}
    ordered = sorted(values)
    return {
        label: ordered[(len(ordered) * p - 1) // 1000] / 1000
        for label, p in (("p50", 500), ("p99", 990), ("p999", 999), ("max", 1000))
    }


def approved(key: int, t: int, action: JointTarget, expiry: int) -> Message:
    cmd = authorize(
        CELL, "A", action, SPACE, command_id=key, now_ns=t, expires_ns=expiry
    )
    if not isinstance(cmd, AuthorizedCommand):
        raise RuntimeError(cmd)
    return encode(cmd)


def retirement(send: Exchange, hold_ms: int, gap_ms: int) -> Message:
    action = JointTarget(SPACE, (0.25, -0.5, 0.75), hold_ms * MS)
    t = monotonic_ns()
    cmd = approved(42, t, action, t + SECOND)
    receipt = send(dict(op="receive", command=cmd, delay_ns=2 * MS if gap_ms else 0))
    if receipt["event"] != "received":
        raise RuntimeError(receipt)
    revoke = monotonic_ns()
    transfer = handoff(CELL, SPACE.interface, Revoke("A", "B")).cell
    if gap_ms:
        sleep(gap_ms / 1000)
    request = dict(op="retire", session="load", resource="arm", generation=8)
    first = send(request)
    invalidation = first["at_ns"]
    report = first
    if report["event"] == "draining":
        sleep((hold_ms + 5) / 1000)
        report = send(request)
    if report["event"] != "retired":
        raise RuntimeError(report)
    confirmed = confirm_retirement(
        transfer, report["session"], report["resource"], report["generation"]
    )
    if handoff(confirmed.cell, SPACE.interface, RequestGrant("B")).outcome != "granted":
        raise RuntimeError("Invalid confirmation")
    delayed = send(dict(op="receive", command={**cmd, "id": 43}))
    if delayed["event"] != "stale_generation":
        raise RuntimeError(delayed)
    log = send({"op": "inspect"})
    events = log["events"]
    if not events and not log["starts"] and first["event"] == "retired":
        return dict(cancelled=True, invalidation_us=(invalidation - revoke) / 1000)
    if [e["event"] for e in events] != ["started", "completed"] or log["starts"] != [
        cmd
    ]:
        raise RuntimeError(log)
    start, end = (e["at_ns"] for e in events)
    if not (start <= invalidation and start + hold_ms * MS <= end <= report["at_ns"]):
        raise RuntimeError(log)
    return dict(
        cancelled=False,
        start_us=(start - revoke) / 1000,
        invalidation_us=(invalidation - revoke) / 1000,
        last_effect_us=(end - revoke) / 1000,
        draining=first["event"] == "draining",
    )


def measure(send: Exchange, hz: int, ms: int, stall_ms: int, burst: int) -> Message:
    period = SECOND // hz
    count = hz * ms // 1000
    hold = min(100_000, period // 4)
    action = JointTarget(SPACE, (0.25, -0.5, 0.75), hold)
    received: dict[int, int] = {}
    counts: Counter[str] = Counter()
    lateness = []
    first = monotonic_ns() + 5 * MS
    for i in range(count):
        planned = first + (i // burst) * burst * period
        expiry = planned + period
        wait_until(planned)
        if stall_ms and i == count // 2:
            sleep(stall_ms / 1000)
        now = monotonic_ns()
        lateness.append(now - planned)
        decision = authorize(
            CELL, "A", action, SPACE, command_id=i, now_ns=now, expires_ns=expiry
        )
        if not isinstance(decision, AuthorizedCommand):
            if decision not in ("expired", "insufficient_time"):
                raise RuntimeError(decision)
            counts["supervisor_late"] += 1
            continue
        check = dispatch_check(CELL, decision, SPACE, monotonic_ns())
        if check != "ready":
            if check not in ("expired", "insufficient_time"):
                raise RuntimeError(check)
            counts["supervisor_late"] += 1
            continue
        reply = send(dict(op="receive", command=encode(decision)))
        event = reply["event"]
        if event == "received":
            received[i] = reply["at_ns"]
        elif event in ("expired", "insufficient_time", "busy"):
            counts["receipt_" + event] += 1
        else:
            raise RuntimeError(reply)
    sleep(0.025)
    log = send({"op": "inspect"})
    starts: dict[int, int] = {}
    completed = set()
    ages = []
    queues = []
    overshoot = []
    late_finishes = 0
    running = None
    pending = set(received)
    for row in log["events"]:
        key = row["id"]
        planned = first + (key // burst) * burst * period
        expiry = planned + period
        at = row["at_ns"]
        event = row["event"]
        if event == "completed":
            if running != key or at < starts[key] + hold:
                raise RuntimeError(row)
            completed.add(key)
            overshoot.append(at - starts[key] - hold)
            late_finishes += int(at > expiry)
            running = None
            continue
        pending.remove(key)
        if event == "started":
            if (
                running is not None
                or not planned <= received[key] <= at <= expiry - hold
            ):
                raise RuntimeError(row)
            starts[key] = at
            running = key
            ages.append(at - planned)
            queues.append(at - received[key])
        elif event in ("expired", "insufficient_time"):
            counts["queued_" + event] += 1
        else:
            raise RuntimeError(row)
    if [c["id"] for c in log["starts"]] != list(starts):
        raise RuntimeError("Inconsistent start history")
    counts["unresolved"] = len(pending) + len(starts) - len(completed)
    counts["completed"] = len(completed)
    if counts.total() != count:
        raise RuntimeError(counts)
    return dict(
        hz=hz,
        period_ns=period,
        hold_ns=hold,
        stall_ms=stall_ms,
        burst=burst,
        attempts=count,
        starts=len(starts),
        outcomes=dict(counts),
        late_completions=late_finishes,
        start_age_us=stats(ages),
        queue_us=stats(queues),
        wake_late_us=stats(overshoot),
        sender_late_us=stats(lateness),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(os.environ.get("CARGO_TARGET_DIR", "target"))
        / "release/cosi-executor",
    )
    parser.add_argument("--cpus", type=int, nargs=2, metavar=("SUPERVISOR", "EXECUTOR"))
    parser.add_argument(
        "--rates", nargs="+", type=int, default=[1000, 2500, 5000, 10000, 20000, 40000]
    )
    parser.add_argument("--ms", type=int, default=500)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--stall-ms", type=int, default=0)
    parser.add_argument("--tight-timers", action="store_true")
    parser.add_argument("--handoff", action="store_true")
    parser.add_argument("--burst", type=int, default=1)
    args = parser.parse_args()
    if not (
        1 <= args.repeats <= 20
        and 100 <= args.ms <= 5000
        and 0 <= args.stall_ms <= args.ms
        and 1 <= args.burst <= 100
        and all(10 <= r <= 100000 and r * args.ms <= 100_000_000 for r in args.rates)
    ):
        parser.error(
            "Use 1–20 repeats, 100–5000 ms, bursts of 1–100, 10–100000 Hz and at most 100000 attempts per trial"
        )
    for rep in range(args.repeats):
        if args.handoff:
            for hold, gap in [(5, 0), (20, 0), (20, 5)]:
                for binary in (
                    [None, args.binary] if rep % 2 == 0 else [args.binary, None]
                ):
                    with worker(binary, args.cpus, args.tight_timers) as send:
                        sample = retirement(send, hold, gap)
                    print(
                        json.dumps(
                            dict(
                                engine="rust" if binary else "python",
                                run=rep,
                                hold_ms=hold,
                                gap_ms=gap,
                                **sample,
                            )
                        ),
                        flush=True,
                    )
            continue
        for hz in args.rates:
            for binary in [None, args.binary] if rep % 2 == 0 else [args.binary, None]:
                with worker(binary, args.cpus, args.tight_timers) as send:
                    result = measure(send, hz, args.ms, args.stall_ms, args.burst)
                print(
                    json.dumps(
                        dict(
                            engine="rust" if binary else "python",
                            run=rep,
                            tight_timers=args.tight_timers,
                            **result,
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
