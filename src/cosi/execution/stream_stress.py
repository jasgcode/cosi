import argparse
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path
from threading import Event
from time import monotonic_ns, process_time_ns, sleep

from cosi.execution.client import Message, executor
from cosi.execution.protocol import encode, open_session
from cosi.execution.simulation import simulation
from cosi.execution.streaming import InferenceWorker, ObservationBuffer
from cosi.execution.stress import MS, SECOND, SPACE, stats
from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import AuthorizedCommand, ExecutionLimits, dispatch_check
from cosi.kernel.observations import (
    Frame,
    Job,
    Proposal,
    Requirements,
    Snapshot,
    authorize_proposal,
    prepare,
)
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned

MODES = ("serial", "fifo", "latest", "history")
CELL = Cell(
    ResourceMap(
        "stream",
        (
            Interface(SPACE.interface, "arm", "control"),
            Interface("camera", "camera", "observe"),
        ),
        {"camera": frozenset(["A"])},
    ),
    {"arm": Owned("A", 7)},
)
LIMITS = ExecutionLimits(5 * MS, 8 * MS)
SESSION = open_session("stream", 7, SPACE, LIMITS)


def target(elapsed_ns: int) -> float:
    phase = (elapsed_ns % 2_000_000_000) / 1_000_000_000
    return 0.8 - 1.6 * abs(phase - 1.0)


def extrapolate(points: tuple[tuple[int, float], ...], at_ns: int) -> float:
    if not points:
        raise ValueError("points must not be empty")
    if len(points) == 1:
        return max(-1.0, min(1.0, float(points[-1][1])))
    (t0, p0), (t1, p1) = points[-2], points[-1]
    dt = t1 - t0
    if dt <= 0:
        return max(-1.0, min(1.0, float(p1)))
    velocity = (p1 - p0) / dt
    predicted = p1 + velocity * (at_ns - t1)
    return max(-1.0, min(1.0, predicted))


@dataclass(frozen=True)
class Trial:
    strategy: str
    hz: int
    inference_ms: int
    duration_ms: int
    freshness_ms: int
    delay_ms: int
    phase_ms: int = 217
    capacity: int = 8
    drop_every: int = 0

    def __post_init__(self) -> None:
        if (
            self.strategy not in MODES
            or not 1 <= self.hz <= 1000
            or not 1 <= self.inference_ms <= 5000
            or not 1 <= self.duration_ms <= 60000
            or not 1 <= self.freshness_ms <= 60000
            or not 0 <= self.delay_ms < self.inference_ms
            or not 0 <= self.phase_ms < 1000
            or not 2 <= self.capacity <= 1024
            or self.drop_every < 0
        ):
            raise ValueError(
                "Invalid trial or delivery delay reaches the next inference"
            )

    def frame(self, seq: int, origin: int, received: int) -> Frame:
        at = (seq - 1) * SECOND // self.hz
        return Frame(
            "camera", seq, origin + at, received, target(at + self.phase_ms * MS)
        )

    @property
    def count(self) -> int:
        return (self.hz * self.duration_ms + 999) // 1000


def predict(snapshot: Snapshot, now: int) -> JointTarget:
    points = tuple((f.captured_ns, f.value) for f in snapshot.frames)
    return JointTarget(SPACE, (extrapolate(points, now), 0, 0), MS)


class Run:
    def __init__(self, trial: Trial, origin: int):
        self.trial = trial
        self.origin = origin
        self.end = origin + trial.duration_ms * MS
        self.buffer = ObservationBuffer(CELL.resources, trial.capacity)
        self.req = Requirements(
            ("camera",),
            trial.freshness_ms * MS,
            0,
            history=2 if trial.strategy == "history" else 1,
            max_gap_ns=(2 * SECOND + trial.hz - 1) // trial.hz,
        )
        self.cursor = 0
        self.barrier = origin - 1
        self.proposals: dict[int, Proposal] = {}
        self.refusals: Counter[str] = Counter()
        self.commands: dict[int, AuthorizedCommand] = {}
        self.used: set[int] = set()

    def select(self, now: int) -> Job | None:
        snap = self.buffer.select(
            "A", self.req, now, after=self.cursor, fifo=self.trial.strategy == "fifo"
        )
        if isinstance(snap, str):
            if snap not in ("missing", "gap", "stale"):
                raise RuntimeError(snap)
            return None
        if snap.frames[-1].captured_ns <= self.barrier:
            return None
        self.cursor = snap.frames[-1].sequence
        self.used.update(f.sequence for f in snap.frames)
        job = prepare(CELL, snap, SPACE, self.cursor)
        if isinstance(job, str):
            raise RuntimeError(job)
        return job

    def authorize(self, result: Proposal, now: int) -> AuthorizedCommand | None:
        key = result.job.id
        if key in self.proposals:
            raise RuntimeError("Repeated inference on one frame")
        self.proposals[key] = result
        if now > self.end:
            self.refusals["outside_window"] += 1
            return None
        cmd = authorize_proposal(CELL, result, LIMITS, now)
        if isinstance(cmd, str):
            self.refusals[cmd] += 1
            return None
        if now + self.trial.delay_ms * MS + cmd.action.hold_ns > self.end:
            self.refusals["outside_window"] += 1
            return None
        if dispatch_check(CELL, cmd, SPACE, now, LIMITS) != "ready":
            raise RuntimeError(cmd)
        self.commands[key] = cmd
        return cmd

    def summarize(self, frames: int, events: list[Message]) -> Message:
        starts = []
        ages = []
        revisions = []
        overruns = 0
        terminal = set()
        for event in events:
            key = event["id"]
            cmd = self.commands[key]
            at = event["at_ns"]
            if event["event"] in ("completed", "overrun"):
                overruns += event["event"] == "overrun"
                terminal.add(key)
            elif event["event"] == "started":
                snap = self.proposals[key].job.snapshot
                capture = snap.frames[-1].captured_ns
                if (
                    not capture
                    <= cmd.issued_ns
                    <= at
                    <= cmd.expires_ns - cmd.action.hold_ns
                    or cmd.expires_ns > snap.fresh_until_ns
                ):
                    raise RuntimeError("Stale start", event)
                ages.append(at - capture)
                starts.append(
                    (
                        at - self.origin,
                        capture - self.origin,
                        cmd.action.positions_rad[0],
                    )
                )
            elif event["event"] in (
                "expired",
                "insufficient_time",
                "insufficient_reserve",
            ):
                self.refusals[event["event"]] += 1
            else:
                raise RuntimeError(event)
        if len(terminal) != len(starts) or len(starts) + self.refusals.total() != len(
            self.proposals
        ):
            raise RuntimeError("Missing execution evidence", events)
        i = 0
        position = 0.0
        error = 0.0
        phase = self.trial.phase_ms * MS
        for t in range(0, self.end - self.origin, MS):
            while i < len(starts) and starts[i][0] <= t:
                position = starts[i][2]
                i += 1
            error += abs(position - target(t + phase))
        turns = range(SECOND - phase, self.end - self.origin, SECOND)
        for turn in turns:
            direction = -1 if ((turn + phase) // SECOND) % 2 else 1
            for before, after in zip(starts, starts[1:], strict=False):
                if (
                    after[1] >= turn
                    and after[0] < min(turn + SECOND, self.end - self.origin)
                    and direction * (after[2] - before[2]) > 0
                ):
                    revisions.append(after[0] - turn)
                    break
        return dict(
            **asdict(self.trial),
            frames=frames,
            skipped_captures=self.trial.count - frames,
            unused_frames=frames - len(self.used),
            inferences=len(self.proposals),
            starts=len(starts),
            overruns=overruns,
            refusals=dict(self.refusals),
            age_us=stats(ages),
            inference_us=stats(
                [r.finished_ns - r.started_ns for r in self.proposals.values()]
            ),
            tracking_mae=error / self.trial.duration_ms,
            reversals=len(turns),
            missed_reversals=len(turns) - len(revisions),
            response_us=stats(revisions),
        )


def replay(trial: Trial, binary: Path | None) -> Message:
    run = Run(trial, 0)
    events = []
    now = 0
    seq = 0
    produced = 0
    cost = trial.inference_ms * MS
    with executor(binary) as send:
        if send(SESSION)["event"] != "opened":
            raise RuntimeError("Executor refused session")
        while seq < trial.count or now + cost <= run.end:
            while seq < trial.count and (at := seq * SECOND // trial.hz) <= now:
                seq += 1
                if trial.drop_every and seq % trial.drop_every == 0:
                    continue
                produced += 1
                if run.buffer.publish(trial.frame(seq, 0, at)) != "accepted":
                    raise RuntimeError("Invalid scripted frame")
            job = run.select(now) if now + cost <= run.end else None
            if job is None:
                if seq == trial.count:
                    break
                now = seq * SECOND // trial.hz
                continue
            finish = now + cost
            proposal = Proposal(job, now, finish, predict(job.snapshot, finish))
            now = finish
            command = run.authorize(proposal, now)
            if command:
                receipt = send(dict(op="receive", command=encode(command), now_ns=now))
                if receipt["event"] != "received":
                    raise RuntimeError(receipt)
                at = now + trial.delay_ms * MS
                start = send(dict(op="advance", now_ns=at))
                events.append(start)
                if start["event"] == "started":
                    at += command.action.hold_ns
                    events.append(send(dict(op="advance", now_ns=at)))
                if trial.strategy == "serial":
                    now = at
            if trial.strategy == "serial":
                run.barrier = now
    return run.summarize(produced, events)


def capture(run: Run, wake: Event, lag: list[int], publish: list[int]) -> None:
    trial = run.trial
    for seq in range(1, trial.count + 1):
        if trial.drop_every and seq % trial.drop_every == 0:
            continue
        at = run.origin + (seq - 1) * SECOND // trial.hz
        if (delay := at - monotonic_ns()) > 0:
            sleep(delay / SECOND)
        now = monotonic_ns()
        if now >= min(run.end, run.origin + seq * SECOND // trial.hz):
            continue
        frame = trial.frame(seq, run.origin, now)
        before = monotonic_ns()
        if run.buffer.publish(frame) != "accepted":
            raise RuntimeError("Invalid capture")
        publish.append(monotonic_ns() - before)
        lag.append(now - at)
        wake.set()


def live(trial: Trial, binary: Path | None) -> Message:
    def policy(snapshot: Snapshot) -> JointTarget:
        sleep(trial.inference_ms / 1000)
        return predict(snapshot, monotonic_ns())

    lag: list[int] = []
    publish: list[int] = []
    selection: list[int] = []
    wake = Event()
    with (
        simulation(binary, SESSION, persistent=True, async_ipc=True) as rig,
        InferenceWorker(policy) as worker,
        ThreadPoolExecutor(max_workers=1) as camera,
    ):
        if rig.opened["event"] != "opened":
            raise RuntimeError(rig.opened)
        run = Run(trial, monotonic_ns() + 5 * MS)
        cpu = process_time_ns()
        producer = camera.submit(capture, run, wake, lag, publish)
        while monotonic_ns() + trial.inference_ms * MS <= run.end:
            wake.clear()
            now = monotonic_ns()
            job = run.select(now)
            if job is None:
                wake.wait(max(0, (run.end - now) / SECOND))
                continue
            selection.append(monotonic_ns() - now)
            if not worker.submit(job):
                raise RuntimeError("Overlapping inference")
            result = worker.take(timeout=trial.inference_ms / 1000 + 1)
            if not isinstance(result, Proposal):
                raise RuntimeError("Missing inference result")
            cmd = run.authorize(result, monotonic_ns())
            if cmd:
                reply = rig.submit(encode(cmd), delay_ns=trial.delay_ms * MS)
                if reply["event"] != "received":
                    if reply["event"] not in (
                        "busy",
                        "expired",
                        "insufficient_reserve",
                        "insufficient_time",
                    ):
                        raise RuntimeError(reply)
                    run.refusals[reply["event"]] += 1
                elif trial.strategy == "serial":
                    deadline = monotonic_ns() + SECOND
                    while not any(
                        e["id"] == cmd.id and e["event"] != "started"
                        for e in rig.events()
                    ):
                        if monotonic_ns() >= deadline:
                            raise TimeoutError("Missing terminal evidence")
                        sleep(0.0002)
            if trial.strategy == "serial":
                run.barrier = monotonic_ns()
        producer.result()
        cpu_ms = (process_time_ns() - cpu) / MS
        sleep(0.025)
        events = rig.events()
        observed = rig.observe()
        if [x["id"] for x in observed["starts"]] != [
            e["id"] for e in events if e["event"] == "started"
        ]:
            raise RuntimeError("Controller history mismatch")
        return dict(
            **run.summarize(len(lag), events),
            capture_late_us=stats(lag),
            publish_us=stats(publish),
            selection_us=stats(selection),
            supervisor_cpu_ms=cpu_ms,
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--binary",
        type=Path,
        default=Path(os.environ.get("CARGO_TARGET_DIR", "target"))
        / "release/cosi-executor",
    )
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--rates", nargs="+", type=int, default=[30, 60])
    parser.add_argument("--costs", nargs="+", type=int, default=[5, 50, 100, 200])
    parser.add_argument("--ms", type=int, default=3000)
    parser.add_argument("--freshness-ms", type=int, default=250)
    parser.add_argument("--delay-ms", type=int, default=1)
    parser.add_argument("--capacity", type=int, default=8)
    parser.add_argument("--drop-every", type=int, default=0)
    parser.add_argument("--repeats", type=int, default=1, choices=range(1, 21))
    args = parser.parse_args()
    for rep, hz, cost in product(range(args.repeats), args.rates, args.costs):
        for mode in MODES[rep % 4 :] + MODES[: rep % 4]:
            case = Trial(
                mode,
                hz,
                cost,
                args.ms,
                args.freshness_ms,
                args.delay_ms,
                (217 + rep * 379) % 1000,
                args.capacity,
                args.drop_every,
            )
            previous = None
            for binary in [None, args.binary] if rep % 2 == 0 else [args.binary, None]:
                row = live(case, binary) if args.live else replay(case, binary)
                if not args.live and previous is not None and row != previous:
                    raise RuntimeError("Scripted executor disagreement", row, previous)
                previous = row
                print(
                    json.dumps(
                        dict(
                            **row,
                            live=args.live,
                            run=rep,
                            engine="rust" if binary else "python",
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
