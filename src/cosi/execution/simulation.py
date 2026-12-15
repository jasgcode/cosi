import json
import os
import select
import signal
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from cosi.execution.client import Message
from cosi.execution.link import Link

type Process = subprocess.Popen[bytes]


@contextmanager
def freeze(process: Process) -> Generator[None]:
    process.send_signal(signal.SIGSTOP)
    try:
        _, status = os.waitpid(process.pid, os.WUNTRACED)
        if not os.WIFSTOPPED(status):
            raise RuntimeError("Worker did not suspend")
        yield
    finally:
        process.send_signal(signal.SIGCONT)


def exchange(child: Process, msg: Message) -> Message:
    reader, writer = child.stdout, child.stdin
    assert reader and writer
    writer.write(json.dumps(msg, allow_nan=False).encode() + b"\n")
    writer.flush()
    if not select.select([reader], [], [], 5)[0]:
        raise TimeoutError("No response from simulation")
    line = reader.readline()
    if not line:
        raise EOFError("Simulation process exited")
    return json.loads(line)


@dataclass
class Simulation:
    controller: Process
    executor: Process
    link: Link
    opened: Message
    killed: bool = False

    def send(self, msg: Message) -> Message:
        return exchange(self.executor, msg)

    def submit(self, cmd: Message, delay_ns: int = 0) -> Message:
        return self.send(dict(op="receive", command=cmd, delay_ns=delay_ns))

    def device(self, msg: Message) -> Message:
        return self.link.exchange(msg)

    def observe(self) -> Message:
        return self.device({"op": "inspect"})

    def events(self) -> list[Message]:
        return self.send({"op": "inspect"})["events"]

    def kill_executor(self) -> None:
        self.executor.kill()
        self.executor.wait(timeout=2)
        self.killed = True


@contextmanager
def child(args: list[str]) -> Generator[Process]:
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            yield proc
        finally:
            assert proc.stdin
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise


@contextmanager
def simulation(
    binary: Path | None,
    session: Message,
    *,
    persistent: bool = False,
    async_ipc: bool = False,
    exchange_us: int = 1000000,
    metrics: bool = False,
    **options: int | bool,
) -> Generator[Simulation]:
    with TemporaryDirectory() as folder:
        path = str(Path(folder) / "pack.sock")
        with child(
            [sys.executable, "-m", "cosi.execution.controller", path]
        ) as controller:
            if exchange(controller, dict(session=session, options=options)) != {
                "event": "ready"
            }:
                raise RuntimeError("Controller initialization failed")
            args = [str(binary)] if binary else [sys.executable, "-m", "cosi.execution"]
            args.extend(["--realtime", "--controller", path])
            if persistent:
                args.append("--persistent")
            if async_ipc:
                args.append("--async-ipc")
            if exchange_us != 1000000:
                args.extend(["--exchange-us", str(exchange_us)])
            if metrics:
                args.append("--metrics")
            with child(args) as worker:
                opened = exchange(worker, session)
                rig = Simulation(controller, worker, Link(path), opened)
                yield rig
            if worker.returncode and not rig.killed:
                raise subprocess.CalledProcessError(worker.returncode, args)
        if controller.returncode:
            raise RuntimeError("Controller exited unexpectedly")
