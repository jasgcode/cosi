import json
import os
import random
import select
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from time import monotonic_ns
from types import TracebackType

MIB = 1024**2
SECOND = 1_000_000_000
INTENSITIES = ("light", "moderate", "heavy")
RATES = {
    "sequential-write": (10, 100, 300),
    "sequential-read": (25, 250, 750),
    "random-write": (100, 1000, 5000),
    "competing-commit": (10, 50, 100),
    "burst": (8, 64, 256),
}
LOADS = ("idle", *RATES)


class LoadError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Profile:
    size: int
    interval_ns: int


def profile(name: str, intensity: str) -> Profile:
    rate = RATES[name][INTENSITIES.index(intensity)]
    match name:
        case "burst":
            return Profile(rate * MIB, SECOND)
        case "random-write":
            return Profile(4096, SECOND // rate)
        case "competing-commit":
            return Profile(0, SECOND // rate)
        case _:
            return Profile(MIB, SECOND * MIB // (rate * 1_000_000))


def counters() -> dict[str, int]:
    values = {}
    for line in Path("/proc/self/io").read_text().splitlines():
        key, val = line.split(":")
        if key in ("read_bytes", "write_bytes"):
            values[key] = int(val)
    return values


def system_io(folder: Path) -> dict[str, int]:
    device = folder.stat().st_dev
    counts = {}
    try:
        for line in Path("/proc/diskstats").read_text().splitlines():
            fields = line.split()
            if (int(fields[0]), int(fields[1])) == (os.major(device), os.minor(device)):
                counts["device_read_bytes"] = int(fields[5]) * 512
                counts["device_write_bytes"] = int(fields[9]) * 512
                break
        for line in Path("/proc/pressure/io").read_text().splitlines():
            counts["io_" + line.split()[0] + "_us"] = int(line.split("total=")[1])
    except OSError:
        pass
    return counts


def prepare(
    folder: Path, name: str, size: int, stack: ExitStack
) -> Callable[[int], None]:
    if name == "competing-commit":
        path = folder / "competitor.sqlite"
        path.touch(exist_ok=False)
        db = stack.enter_context(closing(sqlite3.connect(path)))
        if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise LoadError("WAL unavailable")
        db.executescript(
            "PRAGMA synchronous=FULL; CREATE TABLE counter(value INTEGER); INSERT INTO counter VALUES(0);"
        )

        def commit(index: int) -> None:
            db.execute("UPDATE counter SET value=value+1")
            db.commit()

        return commit

    file = stack.enter_context((folder / "work.bin").open("x+b", buffering=0))
    fd = file.fileno()
    slots = max(1, 64 * MIB // size)
    block = os.urandom(size)
    rng = random.Random(42)
    if name == "sequential-read":
        for _ in range(slots):
            if file.write(block) != size:
                raise LoadError("Short preparation write")
        os.fdatasync(fd)

    def transfer(index: int) -> None:
        offset = (
            rng.randrange(slots) if name == "random-write" else index % slots
        ) * size
        if name == "sequential-read":
            if offset == 0:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            if len(os.pread(fd, size, offset)) != size:
                raise LoadError("Short read")
        else:
            if os.pwrite(fd, block, offset) != size:
                raise LoadError("Short write")
            if (
                name == "burst"
                or (index + 1) % (256 if name == "random-write" else 16) == 0
            ):
                os.fdatasync(fd)

    if name != "sequential-read":
        stack.callback(os.fdatasync, fd)
    return transfer


def worker(folder: Path, name: str, intensity: str, limit: int) -> None:
    signal.alarm(limit)
    spec = profile(name, intensity)
    with ExitStack() as stack:
        perform = prepare(folder, name, spec.size, stack)
        before = counters()
        start = monotonic_ns()
        due = start
        count = 0
        while True:
            if select.select(
                [sys.stdin], [], [], max(0, due - monotonic_ns()) / SECOND
            )[0]:
                break
            perform(count)
            count += 1
            if count == 1:
                print("ready", flush=True)
            due = max(due + spec.interval_ns, monotonic_ns() - spec.interval_ns)
        elapsed = monotonic_ns() - start
        io = {k: v - before[k] for k, v in counters().items()}
    print(
        json.dumps(
            dict(
                operations=count,
                bytes=spec.size * count,
                elapsed_ns=elapsed,
                target_ops_s=SECOND / spec.interval_ns,
                ops_s=count * SECOND / elapsed,
                **io,
            )
        ),
        flush=True,
    )


class Load:
    def __init__(self, folder: Path, name: str, intensity: str, limit: int):
        if name not in LOADS or intensity not in INTENSITIES or not 1 <= limit <= 3600:
            raise ValueError("Invalid workload or runtime")
        self.folder = folder
        self.name = name
        self.intensity = intensity
        self.limit = limit
        self.process: subprocess.Popen[str] | None = None
        self.metrics: dict[str, int | float] = {"operations": 0, "bytes": 0}

    def __enter__(self) -> Load:
        try:
            if self.name != "idle":
                self._start()
            self.before = system_io(self.folder)
        except BaseException:
            self._abort()
            raise
        return self

    def _start(self) -> None:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "cosi_experiments.storage_load",
                str(self.folder),
                self.name,
                self.intensity,
                str(self.limit),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.process = process
        assert process.stdout is not None
        if (
            not select.select([process.stdout], [], [], 10)[0]
            or process.stdout.readline() != "ready\n"
        ):
            raise LoadError("Storage worker did not become ready")

    def _abort(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.communicate(timeout=5)

    def __exit__(
        self,
        error: type[BaseException] | None,
        value: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if error:
            self._abort()
            return
        try:
            after = system_io(self.folder)
            if self.process is not None:
                stdout, _ = self.process.communicate(timeout=10)
                if self.process.returncode:
                    raise LoadError(
                        f"Storage worker exited with {self.process.returncode}"
                    )
                self.metrics = json.loads(stdout)
            self.metrics.update(
                {k: v - self.before[k] for k, v in after.items() if k in self.before}
            )
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            raise LoadError("Missing workload results") from exc
        finally:
            if self.process and self.process.poll() is None:
                self._abort()


if __name__ == "__main__":
    worker(Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4]))
