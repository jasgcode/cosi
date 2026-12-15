import asyncio
import json
import os
import sys
from dataclasses import dataclass, replace
from time import CLOCK_MONOTONIC, monotonic_ns

from cosi.execution.link import FRAME_BYTES
from cosi.execution.pack import Command, Config, Message, Pack
from cosi.kernel.authorization import uint


@dataclass(frozen=True, slots=True)
class Options:
    independent_timeout: bool = True
    delivery_ms: int = 0
    report_ms: int = 0
    start_ack_ms: int = 0
    lose_cancel: bool = False
    lose_report: bool = False


class Controller:
    def __init__(self, config: Config, options: Options):
        self.config = config
        self.pack = Pack(replace(config, watchdog_timeout_ns=0))
        self.events: list[Message] = []
        self.terminal: dict[int, Message] = {}
        self.options = options
        self.bound = False
        self.cancel_received_ns: int | None = None

    def advance(self, now: int) -> None:
        running = self.pack.running
        if running and now >= running.due_ns:
            end = self.pack.handle(dict(op="advance", now_ns=now))
            self.events.append(end)
            self.terminal[running.id] = end

    def start(self, msg: Message, now: int) -> Message:
        command = Command(**msg["command"])
        if self.config.watchdog_timeout_ns:
            deadline = msg.get("start_before_ns")
            if deadline is None or not uint(deadline) or now >= deadline:
                return dict(event="supervision_elapsed", at_ns=now, id=command.id)
        if command.not_before_ns > now:
            return dict(event="too_early", at_ns=now, id=command.id)
        if self.pack.running and command.id not in self.pack.seen:
            return dict(event="busy", at_ns=now, id=command.id)
        result = self.pack.handle(
            dict(op="receive", command=msg["command"], now_ns=now)
        )
        if result["event"] != "received":
            return result
        start = self.pack.handle(dict(op="advance", now_ns=now))
        self.events.append(start)
        return start

    def handle(self, msg: Message, now: int) -> Message:
        self.advance(now)
        match msg["op"]:
            case "inspect":
                return {
                    **self.pack.inspect(now),
                    "events": self.events.copy(),
                    "cancel_received_ns": self.cancel_received_ns,
                }
            case "bind":
                if (
                    self.bound
                    or self.config != Config(**msg["config"])
                    or not self.options.independent_timeout
                ):
                    return dict(event="unsupported_controller")
                self.bound = True
                return dict(event="bound", independent_timeout=True)
        if not self.bound:
            return dict(event="unbound")
        match msg["op"]:
            case "start":
                return self.start(msg, now)
            case "poll":
                key = msg["id"]
                running = self.pack.running
                if running and running.id == key:
                    return dict(event="running", id=key, due_ns=running.due_ns)
                if key in self.terminal and not self.options.lose_report:
                    return self.terminal[key]
                return dict(event="controller_unknown", id=key)
            case "cancel":
                if self.cancel_received_ns is None:
                    self.cancel_received_ns = now
                if self.options.lose_cancel:
                    return dict(event="lost")
                return self.pack.handle({**msg, "now_ns": now})
            case "retire":
                return self.pack.handle({**msg, "now_ns": now})
            case _:
                return dict(event="invalid_message")


async def serve(path: str, controller: Controller) -> None:
    loop = asyncio.get_running_loop()
    timer = os.timerfd_create(CLOCK_MONOTONIC, flags=os.TFD_NONBLOCK)
    armed = 0

    def schedule() -> None:
        nonlocal armed
        running = controller.pack.running
        due = running.due_ns if running else 0
        if due != armed:
            os.timerfd_settime_ns(timer, flags=os.TFD_TIMER_ABSTIME, initial=due)
            armed = due

    def wake() -> None:
        nonlocal armed
        try:
            os.read(timer, 8)
        except BlockingIOError:
            return
        armed = 0
        controller.advance(monotonic_ns())
        schedule()

    owner: asyncio.StreamWriter | None = None

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal owner
        try:
            while data := await reader.readline():
                if len(data) > FRAME_BYTES or not data.endswith(b"\n"):
                    return
                msg = json.loads(data.decode("utf-8"))
                if not isinstance(msg, dict):
                    return
                seq = msg.pop("exchange_id")
                if not uint(seq):
                    return
                op = msg["op"]
                if op == "start" and controller.options.delivery_ms:
                    await asyncio.sleep(controller.options.delivery_ms / 1000)
                if owner is not None and owner is not writer and op != "inspect":
                    if op != "start":
                        return
                    cmd = Command(**msg["command"])
                    if (
                        cmd.generation == controller.pack.generation
                        and cmd.id not in controller.pack.seen
                    ):
                        return
                reply = controller.handle(msg, monotonic_ns())
                if op == "bind" and reply["event"] == "bound" and msg.get("persistent"):
                    owner = writer
                schedule()
                if op == "start" and controller.options.start_ack_ms:
                    await asyncio.sleep(controller.options.start_ack_ms / 1000)
                if op == "poll" and controller.options.report_ms:
                    await asyncio.sleep(controller.options.report_ms / 1000)
                frame = json.dumps({**reply, "exchange_id": seq}).encode() + b"\n"
                if len(frame) > FRAME_BYTES and op != "inspect":
                    return
                writer.write(frame)
                await writer.drain()
        except ConnectionError, ValueError, KeyError, TypeError, RecursionError:
            pass
        finally:
            writer.close()

    loop.add_reader(timer, wake)
    try:
        async with await asyncio.start_unix_server(
            handle, path, limit=FRAME_BYTES - 1
        ) as server:
            print(json.dumps(dict(event="ready")), flush=True)
            done = asyncio.Event()
            loop.add_reader(sys.stdin, done.set)
            try:
                await done.wait()
            finally:
                loop.remove_reader(sys.stdin)
                server.close()
                while controller.pack.running:
                    remaining = controller.pack.running.due_ns - monotonic_ns()
                    await asyncio.sleep(max(0, remaining) / 1e9)
                    controller.advance(monotonic_ns())
    finally:
        loop.remove_reader(timer)
        os.close(timer)


if __name__ == "__main__":
    setup = json.loads(sys.stdin.readline())
    config = Config(**{k: v for k, v in setup["session"].items() if k != "op"})
    asyncio.run(serve(sys.argv[1], Controller(config, Options(**setup["options"]))))
