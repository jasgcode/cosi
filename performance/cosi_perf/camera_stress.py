import argparse
import json
import resource
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import product
from threading import Event
from time import monotonic_ns as clock
from time import process_time_ns, sleep
from zlib import crc32

from cosi.execution.camera import CameraBank, Image, Layout
from cosi.execution.client import Message
from cosi.execution.protocol import encode
from cosi.execution.simulation import simulation
from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import dispatch_check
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
from cosi_perf.shared import MS, SECOND, SPACE, stats
from cosi_perf.stream_setup import LIMITS, SESSION

type Images = tuple[Image, ...]
CONFIGS = list(product(("python", "rust"), ("copy", "borrow")))
VGA = Layout(640, 480, "rgb8", 1920)
HD = Layout(1280, 720, "rgb8", 3840)
FHD = Layout(1920, 1080, "rgb8", 5760)
DEPTH = Layout(640, 480, "16UC1", 1280)


@dataclass(frozen=True)
class Scene:
    cameras: tuple[Layout, ...]
    hz: int
    slots: int = 8
    stall: bool = False


SCENES = {
    "pair": Scene((VGA, VGA), 30),
    "depth": Scene((VGA, DEPTH), 30),
    "front": Scene((FHD,), 30),
    "dual": Scene((HD, HD), 60),
    "burst": Scene((HD, HD), 240),
    "pressure": Scene((VGA, VGA), 60, 2, True),
}


class Trial:
    def __init__(self, engine: str, mode: str, scene: str, read: bool):
        self.scene = SCENES[scene]
        self.engine = engine
        self.mode = mode
        self.name = scene
        self.read = read
        self.layouts = {
            f"camera{i}": layout for i, layout in enumerate(self.scene.cameras)
        }
        resources = ResourceMap(
            "stream",
            (
                Interface(SPACE.interface, "arm", "control"),
                *(Interface(k, k, "observe") for k in self.layouts),
            ),
            {k: frozenset(["A", "B"]) for k in self.layouts},
        )
        self.req = Requirements(tuple(self.layouts), 250 * MS, 0)
        self.cell = Cell(
            resources, {"arm": Owned("A", 7)}, observation_requirements=self.req
        )
        self.bank = CameraBank(resources, self.layouts, self.scene.slots, engine, mode)
        self.drops: Counter[str] = Counter()
        self.late: list[int] = []
        self.fill: list[int] = []
        self.publish: list[int] = []
        self.acquire: list[int] = []
        self.verify: list[int] = []
        self.capture_bytes = 0
        self.copy_bytes = 0
        self.verified = 0
        self.digest = 0
        self.held: Images = ()
        self.peak_held = 0
        self.cpu = process_time_ns()

    def capture(self, seq: int, at: int, *, scripted: bool = False) -> None:
        for index, (source, layout) in enumerate(self.layouts.items()):
            before = clock()
            pixels = bytes([(seq + index * 67) % 251]) * layout.size
            checksum = crc32(pixels) if self.read else 0
            now = clock()
            self.fill.append(now - before)
            frame = Frame(source, seq, at, at if scripted else now, checksum)
            start = clock()
            status = self.bank.publish(frame, pixels)
            elapsed = clock() - start
            if status == "accepted":
                self.publish.append(elapsed)
                self.capture_bytes += layout.size
            elif status == "full":
                self.drops[status] += 1
            else:
                raise RuntimeError(status)

    def select(
        self, actor: str, after: int, *, scripted_ns: int | None = None
    ) -> Images:
        now = clock()
        images = self.bank.select(
            actor, self.req, now if scripted_ns is None else scripted_ns, after=after
        )
        elapsed = clock() - now
        if isinstance(images, str):
            if images in ("missing", "skew", "stale"):
                return ()
            raise RuntimeError(images)
        if actor == "A":
            self.acquire.append(elapsed)
        if self.mode == "copy":
            self.copy_bytes += sum(i.layout.size for i in images)
        held = {i.ref: i.layout.size for i in self.held + images}
        self.peak_held = max(self.peak_held, sum(held.values()))
        return images

    def release(self, images: Images) -> None:
        before = clock()
        for image in images:
            if self.read:
                digest = crc32(image.pixels)
                if digest != image.frame.value:
                    raise RuntimeError("Corrupt pixels", image.ref)
                self.digest = (self.digest * 31 + digest) % 2**64
                self.verified += 1
            image.pixels.release()
        self.verify.append(clock() - before)

    def summary(self) -> Message:
        cpu = process_time_ns() - self.cpu
        return dict(
            engine=self.engine,
            mode=self.mode,
            scene=self.name,
            hz=self.scene.hz,
            read=self.read,
            published=len(self.publish),
            acquired=len(self.acquire),
            drops=dict(self.drops),
            capture_bytes=self.capture_bytes,
            copy_bytes=self.copy_bytes,
            pool_bytes=sum(x.size for x in self.layouts.values()) * self.scene.slots,
            peak_pinned_bytes=self.peak_held if self.mode == "borrow" else 0,
            peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            cpu_us_per_frame=cpu / 1000 / max(1, len(self.publish)),
            verified=self.verified,
            digest=self.digest,
            late_us=stats(self.late),
            fill_us=stats(self.fill),
            publish_us=stats(self.publish),
            acquire_us=stats(self.acquire),
            verify_us=stats(self.verify),
        )


def replay(engine: str, mode: str, scene: str, count: int, read: bool) -> Message:
    trial = Trial(engine, mode, scene, read)
    for seq in range(1, count + 1):
        at = seq * SECOND // trial.scene.hz
        trial.capture(seq, at, scripted=True)
        images = trial.select("A", seq - 1, scripted_ns=at)
        if not images or any(i.frame.sequence != seq for i in images):
            raise RuntimeError(
                "Unexpected selection",
                seq,
                trial.drops,
                [i.frame.sequence for i in images],
            )
        trial.release(images)
    return trial.summary()


def produce(trial: Trial, origin: int, end: int, wake: Event) -> None:
    hz = trial.scene.hz
    count = ((end - origin) * hz + SECOND - 1) // SECOND
    for seq in range(1, count + 1):
        at = origin + (seq - 1) * SECOND // hz
        if (delay := at - clock()) > 0:
            sleep(delay / SECOND)
        now = clock()
        if now >= min(end, origin + seq * SECOND // hz):
            trial.drops["schedule"] += len(trial.layouts)
            continue
        trial.late.append(now - at)
        trial.capture(seq, at)
        wake.set()


def live(
    engine: str, mode: str, scene: str, duration: int, cost: int, read: bool
) -> Message:
    wake = Event()
    accepted: dict[int, int] = {}
    refused: Counter[str] = Counter()
    seq = 0
    recovery = 0
    with (
        simulation(None, SESSION, persistent=True, async_ipc=True) as rig,
        ThreadPoolExecutor(1) as camera,
    ):
        if rig.opened["event"] != "opened":
            raise RuntimeError(rig.opened)
        trial = Trial(engine, mode, scene, read)
        origin = clock() + 5 * MS
        end = origin + duration * MS
        midpoint = (origin + end) // 2
        producer = camera.submit(produce, trial, origin, end, wake)
        while clock() + cost * MS < end:
            wake.clear()
            if trial.held and clock() >= midpoint:
                trial.release(trial.held)
                trial.held = ()
            if trial.scene.stall and not trial.held and clock() < midpoint:
                trial.held = trial.select("B", 0)
            images = trial.select("A", seq)
            if not images:
                wake.wait(max(0, (end - clock()) / SECOND))
                continue
            frames = tuple(i.frame for i in images)
            seq = frames[0].sequence
            captured = min(f.captured_ns for f in frames)
            recovery += captured >= midpoint
            snapshot = Snapshot(
                seq, "stream", "A", clock(), frames, captured + trial.req.max_age_ns
            )
            job = prepare(trial.cell, snapshot, SPACE, seq)
            if not isinstance(job, Job):
                trial.release(images)
                if job == "stale":
                    refused[job] += 1
                    continue
                raise RuntimeError(job)
            start = clock()
            sleep(cost / 1000)
            trial.release(images)
            proposal = Proposal(job, start, clock(), JointTarget(SPACE, (0, 0, 0), MS))
            command = authorize_proposal(trial.cell, proposal, LIMITS, clock())
            if isinstance(command, str):
                refused[command] += 1
                continue
            if clock() + 2 * MS > end:
                refused["outside_window"] += 1
                continue
            ready = dispatch_check(trial.cell, command, SPACE, clock(), LIMITS)
            if ready != "ready":
                refused[ready] += 1
                continue
            reply = rig.submit(encode(command), delay_ns=MS)
            if reply["event"] == "received":
                accepted[seq] = captured
            elif reply["event"] in ("busy", "expired", "insufficient_time"):
                refused[reply["event"]] += 1
            else:
                raise RuntimeError(reply)
        producer.result()
        if trial.held:
            trial.release(trial.held)
            trial.held = ()
        sleep(0.025)
        events = rig.events()
        starts = [e for e in events if e["event"] == "started"]
        if [e["id"] for e in starts] != [e["id"] for e in rig.observe()["starts"]]:
            raise RuntimeError("Controller history mismatch")
        for e in events:
            if e["event"] in ("expired", "insufficient_time"):
                refused[e["event"]] += 1
            elif e["event"] not in ("started", "completed", "overrun"):
                raise RuntimeError(e)
        ages = [e["at_ns"] - accepted[e["id"]] for e in starts]
        scheduled = ((duration * trial.scene.hz + 999) // 1000) * len(trial.layouts)
        if (
            len(trial.publish) + trial.drops.total() != scheduled
            or len(ages) + refused.total() != len(trial.acquire)
            or any(age < 0 or age + MS > trial.req.max_age_ns for age in ages)
        ):
            raise RuntimeError("Missing evidence or stale start")
        return dict(
            **trial.summary(),
            scheduled=scheduled,
            duration_ms=duration,
            cost_ms=cost,
            starts=len(ages),
            refusals=dict(refused),
            age_us=stats(ages),
            second_half=recovery,
            overruns=sum(e["event"] == "overrun" for e in events),
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scene", nargs="+", choices=SCENES, default=["pair"])
    parser.add_argument("--cost", type=int, nargs="+", default=[5])
    parser.add_argument("--ms", type=int, default=1500)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--metadata", action="store_true")
    parser.add_argument("--count", type=int, default=0)
    parser.add_argument("--worker", nargs=2)
    args = parser.parse_args()
    if (
        not 1 <= args.repeats <= 20
        or not 100 <= args.ms <= 30000
        or not 0 <= args.count <= 100000
        or not all(0 < c < args.ms for c in args.cost)
    ):
        parser.error("Invalid trial size")
    if args.worker:
        engine, mode = args.worker
        scene = args.scene[0]
        if args.count:
            row = replay(engine, mode, scene, args.count, not args.metadata)
        else:
            row = live(engine, mode, scene, args.ms, args.cost[0], not args.metadata)
        print(json.dumps(row))
        return
    for rep, scene, cost in product(range(args.repeats), args.scene, args.cost):
        order = CONFIGS if rep % 2 == 0 else list(reversed(CONFIGS))
        signature = None
        for engine, mode in order:
            cmd = [
                sys.executable,
                "-m",
                "cosi_perf.camera_stress",
                "--worker",
                engine,
                mode,
                "--scene",
                scene,
                "--cost",
                str(cost),
                "--ms",
                str(args.ms),
                "--count",
                str(args.count),
            ]
            if args.metadata:
                cmd.append("--metadata")
            row = json.loads(subprocess.check_output(cmd))
            if args.count:
                current = (row["digest"], row["verified"], row["published"])
                if signature is not None and signature != current:
                    raise RuntimeError("Replay disagreement")
                signature = current
            print(json.dumps(dict(**row, run=rep)), flush=True)


if __name__ == "__main__":
    main()
