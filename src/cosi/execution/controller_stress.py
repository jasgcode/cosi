import argparse
import json
import os
from pathlib import Path
from time import monotonic_ns, sleep

from cosi.execution.client import Message
from cosi.execution.protocol import open_session
from cosi.execution.simulation import Simulation, freeze, simulation
from cosi.execution.stress import MS, SPACE, measure, worker
from cosi.execution.watchdog_stress import LIMITS, pulse, submit
from cosi.kernel.authorization import ExecutionLimits


def suspended(
    rig: Simulation, delay_ms: int, guarded: bool, limits: ExecutionLimits, hold_ns: int
) -> Message:
    if guarded:
        _, ack = pulse(rig.send, 1)
        if ack["event"] != "heartbeat":
            return dict(setup=ack["event"])
    commands = [(42, hold_ns)]
    if guarded:
        commands.append((43, 4 * MS))
    for key, hold in commands:
        event = submit(rig.send, key, hold, limits)
        if event != "received":
            return dict(setup=event)
    initial = rig.events()
    if [e["event"] for e in initial] != ["started"]:
        return dict(setup="missed_start")
    stopped = before = resume = 0
    if delay_ms:
        with freeze(rig.executor):
            stopped = monotonic_ns()
            sleep(delay_ms / 1000)
            before = monotonic_ns()
            snapshot = rig.observe()
            resume = monotonic_ns()
    sleep(0.03)
    history = rig.observe()
    events = rig.events()
    if [cmd["id"] for cmd in history["starts"]] != [42] or len(history["events"]) != 2:
        raise RuntimeError(history)
    start, end = history["events"]
    terminal = [
        r for r in events if r["event"] in ("preempted", "completed", "overrun")
    ]
    if (
        len(terminal) != 1
        or terminal[0]["occurred_at_ns"] != end["at_ns"]
        or terminal[0]["event"] != end["event"]
    ):
        raise RuntimeError(events)
    elapsed = end["at_ns"] - start["at_ns"]
    expected = "overrun" if elapsed > limits.max_hold_ns else "completed"
    if guarded and elapsed < hold_ns:
        expected = "preempted"
    if (
        end["event"] != expected
        or (elapsed < hold_ns and not guarded)
        or end.get("overrun_ns", 0) != max(0, elapsed - limits.max_hold_ns)
    ):
        raise RuntimeError(history)
    if guarded and not any(
        e["event"] == "watchdog_expired" and e["discarded_id"] == 43 for e in events
    ):
        raise RuntimeError(events)
    finished = bool(
        delay_ms and len(snapshot["events"]) == 2 and stopped <= end["at_ns"] < before
    )
    return dict(
        setup="ready",
        outcome=end["event"],
        requested_hold_us=hold_ns / 1000,
        cap_us=limits.max_hold_ns / 1000,
        paused_before_due=bool(delay_ms and stopped < start["at_ns"] + hold_ns),
        ended_before_probe=finished,
        freeze_us=(resume - stopped) / 1000,
        hold_us=elapsed / 1000,
        overrun_us=end.get("overrun_ns", 0) / 1000,
        evidence_delay_us=(terminal[0]["observed_at_ns"] - end["at_ns"]) / 1000,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(os.environ.get("CARGO_TARGET_DIR", "target"))
        / "release/cosi-executor",
    )
    parser.add_argument(
        "--mode", choices=("freeze", "watchdog", "short", "load"), default="freeze"
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--freeze-ms",
        type=int,
        nargs="+",
        default=[1, 2, 5, 10, 20, 50, 100, 500, 1000],
    )
    parser.add_argument(
        "--rates", type=int, nargs="+", default=[125, 500, 1000, 2500, 5000]
    )
    parser.add_argument("--ms", type=int, default=300)
    args = parser.parse_args()
    if (
        not 1 <= args.repeats <= 20
        or not all(1 <= t <= 2000 for t in args.freeze_ms)
        or not 100 <= args.ms <= 2000
        or not all(10 <= r <= 10000 for r in args.rates)
    ):
        parser.error(
            "Use 1–20 repeats, 1–2000 ms freezes, 100–2000 ms loads and 10–10000 Hz"
        )
    load = args.mode == "load"
    guarded = args.mode == "watchdog"
    limits = ExecutionLimits(5 * MS, 8 * MS) if load else LIMITS
    hold_ns = 19 * MS
    if args.mode == "short":
        limits = ExecutionLimits(MS, 100 * MS)
        hold_ns = MS // 2
        args.freeze_ms = [0, 10]
    config = open_session(
        "load",
        7,
        SPACE,
        limits,
        preempt_latency_ns=0 if load else MS,
        watchdog_timeout_ns=6 * MS if guarded else 0,
    )
    for rep in range(args.repeats):
        for value in args.rates if load else args.freeze_ms:
            for binary in [None, args.binary] if rep % 2 == 0 else [args.binary, None]:
                for external in (
                    ([False, True] if rep % 2 == 0 else [True, False])
                    if load
                    else [True]
                ):
                    if external:
                        with simulation(binary, config) as rig:
                            if rig.opened != {"event": "opened"}:
                                raise RuntimeError(rig.opened)
                            result = (
                                measure(rig.send, value, args.ms, 0, 1, limits)
                                if load
                                else suspended(rig, value, guarded, limits, hold_ns)
                            )
                    else:
                        with worker(binary, None, limits) as send:
                            result = measure(send, value, args.ms, 0, 1, limits)
                    print(
                        json.dumps(
                            dict(
                                engine="rust" if binary else "python",
                                mode=args.mode,
                                external=external,
                                run=rep,
                                requested_ms=args.ms if load else value,
                                **result,
                            )
                        ),
                        flush=True,
                    )


if __name__ == "__main__":
    main()
