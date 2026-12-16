import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic_ns, sleep

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import encode, heartbeat, open_session
from cosi.execution.simulation import Process
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import AuthorizedCommand, ExecutionLimits, authorize
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned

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


WATCHDOG_LIMITS = ExecutionLimits(20 * MS, 100 * MS, MS)


def submit(
    send: Exchange, key: int, hold: int, limits: ExecutionLimits = WATCHDOG_LIMITS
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


def usage(proc: Process) -> Message:
    root = Path("/proc") / str(proc.pid)
    fields = (root / "stat").read_text().split()
    return dict(
        cpu_ms=sum(map(int, fields[13:15])) * 1000 / os.sysconf("SC_CLK_TCK"),
        rss_kib=int(fields[23]) * os.sysconf("SC_PAGE_SIZE") // 1024,
        descriptors=len(list((root / "fd").iterdir())),
    )
