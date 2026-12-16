import argparse
import json
import os
from collections.abc import Iterator
from pathlib import Path
from time import monotonic_ns, process_time_ns, sleep

from cosi.execution.client import Message
from cosi.execution.protocol import open_session
from cosi.execution.simulation import Simulation, freeze, simulation
from cosi.kernel.authorization import ExecutionLimits
from cosi_experiments.shared import MS, SPACE, pulse, submit, usage, wait_until
from cosi_experiments.shared import WATCHDOG_LIMITS as LIMITS
from cosi_experiments.stress import check_finish, measure

CONFIGS: tuple[tuple[str, bool], ...] = (
    ("python", False),
    ("python", True),
    ("rust", False),
    ("rust", True),
)


def trials(
    mode: str,
    rates: list[int],
    delays: list[int],
    repeats: int,
) -> Iterator[tuple[int, int, bool, str, bool]]:
    if repeats < 0:
        raise ValueError("repeats must be non-negative")

    match mode:
        case "load":
            cases = [(value, False) for value in rates]
        case "heartbeat":
            cases = [(value, renew) for value in delays for renew in (False, True)]
        case "cancel" | "freeze":
            cases = [(value, False) for value in delays]
        case _:
            raise ValueError(f"unsupported mode: {mode}")

    count = len(CONFIGS)
    for rep in range(repeats):
        for case_index, (value, renew) in enumerate(cases):
            shift = (rep + case_index) % count
            for pos in range(count):
                engine, asynchronous = CONFIGS[(shift + pos) % count]
                yield rep, value, renew, engine, asynchronous


LOAD_LIMITS = ExecutionLimits(5 * MS, 8 * MS)
TIMEOUT = 20 * MS
BUDGET_US = 1_000_000


def load(rig: Simulation, hz: int, ms: int) -> Message:
    procs = {"executor": rig.executor, "controller": rig.controller}
    before = {name: usage(proc)["cpu_ms"] for name, proc in procs.items()}
    started = process_time_ns()
    row = measure(rig.send, hz, ms, 0, 1, LOAD_LIMITS)
    row["supervisor_cpu_ms"] = (process_time_ns() - started) / MS
    for name, proc in procs.items():
        row[name + "_cpu_ms"] = usage(proc)["cpu_ms"] - before[name]
    return row


def pause(rig: Simulation, delay: int) -> Message:
    deadline = monotonic_ns() + 100 * MS
    while not (events := rig.events()) and monotonic_ns() < deadline:
        sleep(0.0002)
    if not events or events[0]["event"] != "started":
        return dict(setup="missed_start")
    if not delay:
        return dict(paused_before_due=False, ended_before_probe=False, freeze_us=0)
    with freeze(rig.executor):
        stopped = monotonic_ns()
        sleep(delay / 1000)
        before = monotonic_ns()
        snapshot = rig.observe()["events"]
        resume = monotonic_ns()
    return dict(
        paused_before_due=stopped < events[0]["at_ns"] + 19 * MS,
        ended_before_probe=len(snapshot) == 2
        and stopped <= snapshot[1]["at_ns"] < before,
        freeze_us=(resume - stopped) / 1000,
    )


def evidence(rig: Simulation, log: Message, history: Message, hold: int) -> Message:
    if not history["starts"]:
        return dict(setup="missed_start")
    if [cmd["id"] for cmd in history["starts"]] != [42] or len(history["events"]) != 2:
        raise RuntimeError(
            "Expected one controller start and one terminal event", history
        )
    start, end = history["events"]
    if start["event"] != "started" or start["id"] != 42 or end["id"] != 42:
        raise RuntimeError(history)
    duration = end["at_ns"] - start["at_ns"]
    excess = 0
    if duration < hold:
        cancel = history.get("cancel_received_ns")
        if (
            end["event"] != "preempted"
            or cancel is None
            or not start["at_ns"] <= cancel <= end["at_ns"]
        ):
            raise RuntimeError(history)
    else:
        excess = check_finish(
            end, start["at_ns"], history["starts"][0]["expires_ns"], LIMITS
        )
    reports = [
        r
        for r in log["events"]
        if r["event"] in ("completed", "preempted", "overrun", "controller_unknown")
    ]
    if len(reports) != 1 or reports[0].get("id") != 42:
        raise RuntimeError("Expected one terminal result for 42", log["events"])
    terminal = reports[0]
    lag = None
    if terminal["event"] == "controller_unknown":
        ack = rig.send(dict(op="retire", session="load", resource="arm", generation=8))
        if ack["event"] != "controller_unknown":
            raise RuntimeError(ack)
    else:
        if (
            terminal["event"] != end["event"]
            or terminal["occurred_at_ns"] != end["at_ns"]
            or terminal["observed_at_ns"] < end["at_ns"]
            or terminal.get("overrun_ns", 0) != excess
        ):
            raise RuntimeError(terminal)
        lag = (terminal["observed_at_ns"] - end["at_ns"]) / 1000
    return dict(
        setup="ready",
        outcome=terminal["event"],
        controller_event=end["event"],
        hold_us=duration / 1000,
        overrun_us=excess / 1000,
        evidence_delay_us=lag,
    )


def fault(rig: Simulation, mode: str, delay: int, renew: bool) -> Message:
    guarded = mode == "heartbeat"
    hold = (5 if guarded else 19) * MS
    start = monotonic_ns()
    if guarded:
        start, ack = pulse(rig.send, 1)
        if ack["event"] != "heartbeat":
            return dict(setup=ack["event"])
    status = submit(rig.send, 42, hold)
    if status != "received":
        return dict(setup=status)
    row: Message = {}
    issued = 0
    if mode == "freeze":
        row = pause(rig, delay)
        if "setup" in row:
            return row
        sleep(0.05)
    else:
        if renew:
            wait_until(start + 10 * MS)
            issued, ack = pulse(rig.send, 2)
            row.update(
                heartbeat_event=ack["event"],
                heartbeat_response_us=(monotonic_ns() - issued) / 1000,
                heartbeat_issued_us=(issued - start) / 1000,
            )
        elif mode == "cancel":
            wait_until(start + 3 * MS)
            issued = monotonic_ns()
            ack = rig.send(
                dict(op="cancel", session="load", resource="arm", generation=7, id=42)
            )
            row.update(
                cancel_event=ack["event"],
                cancel_response_us=(monotonic_ns() - issued) / 1000,
                cancel_issued_us=(issued - start) / 1000,
            )
        wait_until(start + (delay + 50) * MS)
    log = rig.send(dict(op="inspect"))
    history = rig.observe()
    row.update(evidence(rig, log, history, hold))
    if guarded:
        watch = log["watchdog"]
        deadline = (
            issued if row.get("heartbeat_event") == "heartbeat" else start
        ) + TIMEOUT
        if watch["deadline_ns"] != deadline:
            raise RuntimeError(watch)
        trip = watch["trip"]
        if trip is None and row.get("outcome") != "controller_unknown":
            raise RuntimeError(watch)
        row["detection_late_us"] = (trip["at_ns"] - deadline) / 1000 if trip else None
    elif mode == "cancel":
        received = history.get("cancel_received_ns")
        row["cancel_arrival_us"] = (received - issued) / 1000 if received else None
        if row["setup"] == "ready":
            row["cancel_to_end_us"] = (history["events"][-1]["at_ns"] - issued) / 1000
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(os.environ.get("CARGO_TARGET_DIR", "target"))
        / "release/cosi-executor",
    )
    parser.add_argument(
        "--mode", choices=("load", "heartbeat", "freeze", "cancel"), default="heartbeat"
    )
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--ms", type=int, default=300)
    parser.add_argument(
        "--rates",
        type=int,
        nargs="+",
        default=[125, 500, 1000, 2500, 5000, 7500, 10000, 15000, 20000],
    )
    parser.add_argument(
        "--delays", type=int, nargs="+", default=[0, 5, 20, 50, 100, 500, 1000]
    )
    args = parser.parse_args()
    if (
        not 1 <= args.repeats <= 20
        or not 100 <= args.ms <= 2000
        or not all(10 <= r <= 20000 for r in args.rates)
        or not all(0 <= d <= 1000 for d in args.delays)
    ):
        parser.error(
            "Use 1–20 repeats, 100–2000 ms loads, 10–20000 Hz and 0–1000 ms delays"
        )
    mode = args.mode
    config = open_session(
        "load",
        7,
        SPACE,
        LOAD_LIMITS if mode == "load" else LIMITS,
        preempt_latency_ns=0 if mode == "load" else MS,
        watchdog_timeout_ns=TIMEOUT if mode == "heartbeat" else 0,
    )
    for rep, value, renew, engine, asynchronous in trials(
        mode, args.rates, args.delays, args.repeats
    ):
        with simulation(
            args.binary if engine == "rust" else None,
            config,
            persistent=True,
            async_ipc=asynchronous,
            exchange_us=BUDGET_US,
            report_ms=value if mode == "heartbeat" else 0,
            start_ack_ms=value if mode == "cancel" else 0,
        ) as rig:
            if rig.opened != {"event": "opened"}:
                raise RuntimeError(rig.opened)
            result = (
                load(rig, value, args.ms)
                if mode == "load"
                else fault(rig, mode, value, renew)
            )
        print(
            json.dumps(
                dict(
                    engine=engine,
                    async_ipc=asynchronous,
                    mode=mode,
                    run=rep,
                    requested_ms=args.ms if mode == "load" else value,
                    renew=renew,
                    exchange_us=BUDGET_US,
                    **result,
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
