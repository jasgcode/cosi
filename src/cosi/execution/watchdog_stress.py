import argparse
import gc
import json
import os
from pathlib import Path
from time import monotonic_ns, process_time_ns, sleep

from cosi.execution.client import Exchange, Message
from cosi.execution.protocol import encode, heartbeat
from cosi.execution.stress import CELL, MS, SPACE, stats, worker
from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import AuthorizedCommand, ExecutionLimits, authorize

LIMITS = ExecutionLimits(20 * MS, 100 * MS, MS)


def submit(
    send: Exchange, key: int, hold: int, limits: ExecutionLimits = LIMITS
) -> str:
    now = monotonic_ns()
    decision = authorize(
        CELL,
        "A",
        JointTarget(SPACE, (0, 0, 0), hold),
        SPACE,
        limits,
        command_id=key,
        now_ns=now,
        expires_ns=now + limits.max_authorization_horizon_ns,
    )
    if not isinstance(decision, AuthorizedCommand):
        raise RuntimeError(decision)
    return send(dict(op="receive", command=encode(decision)))["event"]


def pulse(send: Exchange, sequence: int) -> tuple[int, Message]:
    issued = monotonic_ns()
    return issued, send(heartbeat("load", "arm", 7, sequence, issued))


def healthy(
    send: Exchange, timeout: int, interval: int, collect: bool, work_ns: int
) -> Message:
    delays = []
    begin = monotonic_ns()
    cpu = process_time_ns()
    accepted = 0
    failed = None
    for step in range(50):
        remaining = begin + step * interval - monotonic_ns()
        if remaining > 0:
            sleep(remaining / 1e9)
        if collect and step in (10, 30):
            gc.collect()
        if work_ns and step in (10, 30):
            end = monotonic_ns() + work_ns
            while monotonic_ns() < end:
                pass
        if timeout:
            issued, ack = pulse(send, step)
            if ack["event"] != "heartbeat":
                failed = ack["event"]
                break
            delays.append(ack["at_ns"] - issued)
        result = submit(send, step, 100_000)
        if result == "watchdog_expired":
            failed = result
            break
        accepted += int(result == "received")
    log = send(dict(op="inspect"))
    check_starts(log)
    return dict(
        accepted=accepted,
        failure=failed,
        supervisor_cpu_us=(process_time_ns() - cpu) / 1000,
        starts=len(log["starts"]),
        heartbeats=len(delays),
        latency_us=stats(delays),
        expired=bool(log.get("watchdog", {}).get("trip")),
        elapsed_us=(monotonic_ns() - begin) / 1000,
    )


def check_starts(log: Message) -> None:
    watch = log.get("watchdog")
    if not watch or not watch["trip"]:
        return
    if any(
        e["event"] == "started" and e["at_ns"] >= watch["deadline_ns"]
        for e in log["events"]
    ):
        raise RuntimeError(log)


def pause(send: Exchange, stall: int | None, timeout: int) -> Message:
    issued, ack = pulse(send, 1)
    if ack["event"] != "heartbeat":
        return dict(setup=ack["event"])
    for key, hold in ((42, 19), (43, 4)):
        result = submit(send, key, hold * MS)
        if result != "received":
            return dict(setup=result)
    if stall is None:
        return dict(setup="ready", issued=issued)
    before = monotonic_ns()
    sleep(stall / 1000)
    resumed, reply = pulse(send, 2)
    times = dict(
        setup_us=(before - issued) / 1000,
        pause_us=(resumed - issued) / 1000,
        renewal_us=(reply["at_ns"] - issued) / 1000,
    )
    if reply["event"] == "heartbeat":
        if reply["at_ns"] >= issued + timeout:
            raise RuntimeError(reply)
        return dict(setup="ready", resumed=True, **times)
    if reply["event"] != "watchdog_expired":
        raise RuntimeError(reply)
    sleep(0.025)
    log = send(dict(op="inspect"))
    check_starts(log)
    trip = log["watchdog"]["trip"]
    delay = trip["at_ns"] - issued - timeout
    ends = [
        e for e in log["events"] if e["event"] in ("preempted", "completed", "overrun")
    ]
    if delay < 0 or log["outstanding_ns"] or len(ends) != len(log["starts"]):
        raise RuntimeError(log)
    return dict(
        setup="ready",
        resumed=False,
        **times,
        detection_late_us=delay / 1000,
        starts=len(log["starts"]),
        discarded_id=trip["discarded_id"],
        last_effect_us=(ends[-1]["at_ns"] - issued) / 1000 if ends else None,
        outcome=ends[-1]["event"] if ends else "discarded",
    )


def trial(
    binary: Path | None,
    cpus: list[int] | None,
    timeout: int,
    interval: int,
    mode: str,
    stall: int | None,
    collect: bool,
    latency: int,
    work_ns: int = 0,
) -> Message:
    reports: list[Message] = []
    with worker(
        binary,
        cpus,
        LIMITS,
        preempt_latency_ns=latency,
        watchdog_timeout_ns=timeout,
        on_close=reports.append if timeout else None,
    ) as send:
        if mode == "healthy":
            return healthy(send, timeout, interval, collect, work_ns)
        result = pause(send, stall, timeout)
    if mode == "disconnect" and result["setup"] == "ready":
        trip = reports[0]["trip"]
        end = reports[0]["terminal"]
        issued = result.pop("issued")
        result.update(
            reason=trip["event"],
            discarded_id=trip["discarded_id"],
            outcome=end["event"] if end else None,
            last_effect_us=(end["at_ns"] - issued) / 1000 if end else None,
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(os.environ.get("CARGO_TARGET_DIR", "target"))
        / "release/cosi-executor",
    )
    parser.add_argument("--cpus", type=int, nargs=2)
    parser.add_argument(
        "--mode", choices=("healthy", "stall", "disconnect"), required=True
    )
    parser.add_argument("--timeout-ms", type=int, default=6)
    parser.add_argument("--interval-us", type=int, default=2000)
    parser.add_argument("--preempt-us", type=int, default=1000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--work-us", type=int, default=0)
    parser.add_argument("--collect", action="store_true")
    args = parser.parse_args()
    if not (
        1 <= args.repeats <= 20
        and 0 <= args.timeout_ms <= 100
        and 100 <= args.interval_us <= 20000
        and 0 <= args.preempt_us <= 20000
    ):
        parser.error(
            "Expected 1–20 repeats, 0–100 ms timeout, 100–20000 µs interval and 0–20000 µs preemption delay"
        )
    if not 0 <= args.work_us <= 100000:
        parser.error("Choose 0–100000 µs of supervisor work")
    if args.mode != "healthy" and (not args.timeout_ms or args.collect or args.work_us):
        parser.error(
            "Zero timeout, extra work and garbage collection are for healthy runs only"
        )
    stalls: list[int | None] = (
        [1, 2, 5, 10, 20, 50, 100, 500] if args.mode == "stall" else [None]
    )
    for rep in range(args.repeats):
        for stall in stalls:
            for binary in [None, args.binary] if rep % 2 == 0 else [args.binary, None]:
                sample = trial(
                    binary,
                    args.cpus,
                    args.timeout_ms * MS,
                    args.interval_us * 1000,
                    args.mode,
                    stall,
                    args.collect,
                    args.preempt_us * 1000,
                    args.work_us * 1000,
                )
                print(
                    json.dumps(
                        dict(
                            engine="rust" if binary else "python",
                            run=rep,
                            mode=args.mode,
                            timeout_ms=args.timeout_ms,
                            interval_us=args.interval_us,
                            preempt_us=args.preempt_us,
                            collect=args.collect,
                            work_us=args.work_us,
                            stall_ms=stall,
                            **sample,
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
