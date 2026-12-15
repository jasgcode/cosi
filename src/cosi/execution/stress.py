import argparse
import json
import os
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from itertools import product
from pathlib import Path
from time import monotonic_ns, sleep

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import encode, open_session
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import (
    AuthorizedCommand,
    ExecutionLimits,
    authorize,
    dispatch_check,
)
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
    binary: Path | None,
    cpus: list[int] | None,
    limits: ExecutionLimits,
    tight_timers: bool = False,
    *,
    preempt_latency_ns: int = 0,
    watchdog_timeout_ns: int = 0,
    on_close: Callable[[Message], None] | None = None,
) -> Generator[Exchange]:
    original = os.sched_getaffinity(0)
    slack = Path("/proc/self/timerslack_ns")
    default = slack.read_text().strip() if tight_timers else None
    try:
        if cpus:
            os.sched_setaffinity(0, {cpus[1]})
        if default is not None:
            slack.write_text("1")
        with executor(binary, realtime=True, on_close=on_close) as send:
            if default is not None:
                slack.write_text(default)
            os.sched_setaffinity(0, {cpus[0]} if cpus else original)
            session = open_session(
                "load",
                7,
                SPACE,
                limits,
                preempt_latency_ns=preempt_latency_ns,
                watchdog_timeout_ns=watchdog_timeout_ns,
            )
            if send(session) != {"event": "opened"}:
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


def retirement(
    send: Exchange,
    hold_ms: int,
    gap_ms: int,
    limits: ExecutionLimits,
    *,
    preempt_latency_ns: int = 0,
) -> Message:
    action = JointTarget(SPACE, (0.25, -0.5, 0.75), hold_ms * MS)
    t = monotonic_ns()
    decision = authorize(
        CELL,
        "A",
        action,
        SPACE,
        limits,
        command_id=42,
        now_ns=t,
        expires_ns=t + limits.max_authorization_horizon_ns,
    )
    if not isinstance(decision, AuthorizedCommand):
        return dict(refused=decision)
    check = dispatch_check(CELL, decision, SPACE, monotonic_ns(), limits)
    if check != "ready":
        return dict(refused=check)
    cmd = encode(decision)
    receipt = send(dict(op="receive", command=cmd, delay_ns=2 * MS if gap_ms else 0))
    if receipt["event"] in ("expired", "insufficient_time", "insufficient_reserve"):
        return dict(refused=receipt["event"])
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
    result = dict(
        invalidation_us=(invalidation - revoke) / 1000,
        draining=first["event"] == "draining",
        peak_outstanding_ns=log["peak_outstanding_ns"],
    )
    if (
        log["outstanding_ns"]
        or log["peak_outstanding_ns"] > limits.max_authorization_horizon_ns
    ):
        raise RuntimeError("Outstanding work after retirement")
    if not log["starts"] and first["event"] == "retired":
        if events and (
            len(events) != 1
            or events[0]["event"]
            not in ("expired", "insufficient_time", "insufficient_reserve")
        ):
            raise RuntimeError(events)
        return dict(
            **result,
            cancelled=True,
            outcome=events[0]["event"] if events else "discarded",
        )
    if len(events) != 2 or events[0]["event"] != "started" or log["starts"] != [cmd]:
        raise RuntimeError(log)
    start, end = (e["at_ns"] for e in events)
    if not (
        receipt["at_ns"] <= start <= invalidation
        and start + hold_ms * MS + limits.execution_reserve_ns <= cmd["expires_ns"]
        and end <= report["at_ns"]
    ):
        raise RuntimeError(log)
    if end < start + cmd["hold_ns"]:
        if not (
            preempt_latency_ns > 0
            and first["event"] == "draining"
            and end >= invalidation + preempt_latency_ns
            and events[1]["event"] == "preempted"
        ):
            raise RuntimeError(log)
        excess = 0
    else:
        excess = check_finish(events[1], start, cmd["expires_ns"], limits)
    return dict(
        **result,
        cancelled=False,
        start_us=(start - revoke) / 1000,
        last_effect_us=(end - revoke) / 1000,
        overrun_ns=excess,
        outcome=events[1]["event"],
    )


def check_finish(row: Message, start: int, expiry: int, limits: ExecutionLimits) -> int:
    excess = max(0, row["at_ns"] - min(expiry, start + limits.max_hold_ns))
    if (
        row["event"] != ("overrun" if excess else "completed")
        or row.get("overrun_ns", 0) != excess
    ):
        raise RuntimeError(row)
    return excess


def transport_stats(log: Message) -> Message:
    if "transport" not in log:
        return {}
    link = log["transport"]
    samples = link["samples"] or []
    steady = samples[1:]
    return dict(
        connections=link["connections"],
        exchanges=link["exchanges"],
        sample_count=len(samples),
        bind_us=samples[0][3] / 1000 if samples else None,
        connect_us=stats([s[0] for s in steady if s[0]]),
        encode_us=stats([s[1] for s in steady]),
        decode_us=stats([s[2] for s in steady]),
        roundtrip_us=stats([s[3] for s in steady]),
        evidence_delay_us=stats(
            [
                e["observed_at_ns"] - e["occurred_at_ns"]
                for e in log["events"]
                if e["event"] in ("completed", "overrun")
            ]
        ),
    )


def measure(
    send: Exchange,
    hz: int,
    ms: int,
    stall_ms: int,
    burst: int,
    limits: ExecutionLimits,
    hold_ns: int | None = None,
) -> Message:
    period = SECOND // hz
    window = min(period, limits.max_authorization_horizon_ns)
    count = hz * ms // 1000
    hold = hold_ns if hold_ns is not None else min(100_000, period // 4)
    action = JointTarget(SPACE, (0.25, -0.5, 0.75), hold)
    received: dict[int, int] = {}
    counts: Counter[str] = Counter()
    lateness = []
    first = monotonic_ns() + 5 * MS
    for i in range(count):
        planned = first + (i // burst) * burst * period
        expiry = planned + window
        wait_until(planned)
        if stall_ms and i == count // 2:
            sleep(stall_ms / 1000)
        now = monotonic_ns()
        lateness.append(now - planned)
        decision = authorize(
            CELL,
            "A",
            action,
            SPACE,
            limits,
            command_id=i,
            now_ns=now,
            expires_ns=expiry,
        )
        if not isinstance(decision, AuthorizedCommand):
            if decision not in ("expired", "insufficient_time", "insufficient_reserve"):
                raise RuntimeError(decision)
            counts[
                "supervisor_reserve"
                if decision == "insufficient_reserve"
                else "supervisor_late"
            ] += 1
            continue
        check = dispatch_check(CELL, decision, SPACE, monotonic_ns(), limits)
        if check != "ready":
            if check not in ("expired", "insufficient_time", "insufficient_reserve"):
                raise RuntimeError(check)
            counts[
                "supervisor_reserve"
                if check == "insufficient_reserve"
                else "supervisor_late"
            ] += 1
            continue
        reply = send(dict(op="receive", command=encode(decision)))
        event = reply["event"]
        if event == "received":
            received[i] = reply["at_ns"]
        elif event in ("expired", "insufficient_time", "insufficient_reserve", "busy"):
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
    overruns: list[int] = []
    running = None
    pending = set(received)
    for row in log["events"]:
        key = row["id"]
        planned = first + (key // burst) * burst * period
        expiry = planned + window
        at = row["at_ns"]
        event = row["event"]
        if event in ("completed", "overrun"):
            if running != key or at < starts[key] + hold:
                raise RuntimeError(row)
            completed.add(key)
            overshoot.append(at - starts[key] - hold)
            if excess := check_finish(row, starts[key], expiry, limits):
                overruns.append(excess)
            running = None
            continue
        pending.remove(key)
        if event == "started":
            if (
                running is not None
                or not planned
                <= received[key]
                <= at
                <= expiry - hold - limits.execution_reserve_ns
                or hold + limits.execution_reserve_ns > limits.max_hold_ns
            ):
                raise RuntimeError(row)
            starts[key] = at
            running = key
            ages.append(at - planned)
            queues.append(at - received[key])
        elif event in ("expired", "insufficient_time", "insufficient_reserve"):
            counts["queued_" + event] += 1
        else:
            raise RuntimeError(row)
    if log["peak_outstanding_ns"] > window:
        raise RuntimeError("Authorization horizon exceeded")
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
        late_completions=len(overruns),
        overrun_us=stats(overruns),
        window_ns=window,
        peak_outstanding_ns=log["peak_outstanding_ns"],
        start_age_us=stats(ages),
        queue_us=stats(queues),
        wake_late_us=stats(overshoot),
        sender_late_us=stats(lateness),
        **transport_stats(log),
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
    parser.add_argument(
        "--preempt-us",
        type=int,
        default=0,
        help="Mock stop latency for --handoff. Zero drains running holds.",
    )
    parser.add_argument("--burst", type=int, default=1)
    parser.add_argument("--max-hold-ms", type=int, default=5)
    parser.add_argument("--horizon-ms", type=int, default=8)
    parser.add_argument("--reserve-us", nargs="+", type=int, default=[0])
    parser.add_argument("--hold-us", type=int)
    args = parser.parse_args()
    latency = args.preempt_us * 1000
    if not 0 <= latency < 2**64 or (latency and not args.handoff):
        parser.error("--preempt-us needs --handoff and must fit unsigned nanoseconds")
    if any(not 0 <= us < args.max_hold_ms * 1000 for us in args.reserve_us):
        parser.error("Reserve must be nonnegative and smaller than the hold cap")
    if args.hold_us is not None and (
        args.handoff or not 0 < args.hold_us <= args.max_hold_ms * 1000
    ):
        parser.error("--hold-us is for rate sweeps and must fit the hold cap")
    if (
        not 1 <= args.max_hold_ms <= 20
        or not args.max_hold_ms <= args.horizon_ms <= 1000
    ):
        parser.error("Choose a 1–20 ms hold cap and a horizon from that cap to 1000 ms")
    base = ExecutionLimits(args.max_hold_ms * MS, args.horizon_ms * MS)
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
    scenarios = [(args.max_hold_ms, gap) for gap in (0, 5, 20)]
    if args.max_hold_ms > 1:
        scenarios.append((args.max_hold_ms - 1, 5))
    for rep in range(args.repeats):
        engines = [None, args.binary] if rep % 2 == 0 else [args.binary, None]
        for scenario in scenarios if args.handoff else args.rates:
            reserves = args.reserve_us if rep % 2 == 0 else args.reserve_us[::-1]
            for us, binary in product(reserves, engines):
                limits = replace(base, execution_reserve_ns=1000 * us)
                with worker(
                    binary,
                    args.cpus,
                    limits,
                    args.tight_timers,
                    preempt_latency_ns=latency,
                ) as send:
                    if isinstance(scenario, tuple):
                        hold, gap = scenario
                        result = dict(
                            hold_ms=hold,
                            gap_ms=gap,
                            preempt_us=args.preempt_us,
                            **retirement(
                                send, hold, gap, limits, preempt_latency_ns=latency
                            ),
                        )
                    else:
                        result = measure(
                            send,
                            scenario,
                            args.ms,
                            args.stall_ms,
                            args.burst,
                            limits,
                            args.hold_us * 1000 if args.hold_us else None,
                        )
                print(
                    json.dumps(
                        dict(
                            engine="rust" if binary else "python",
                            run=rep,
                            tight_timers=args.tight_timers,
                            max_hold_ms=args.max_hold_ms,
                            reserve_us=us,
                            horizon_ms=args.horizon_ms,
                            **result,
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
