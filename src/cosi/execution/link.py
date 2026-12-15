import json
import socket
from dataclasses import dataclass
from queue import Queue, ShutDown, SimpleQueue
from threading import Thread
from time import monotonic_ns

from cosi.execution.client import Message
from cosi.kernel.authorization import uint

FRAME_BYTES = 65536
BIND_NS = 1_000_000_000


def remaining(deadline: int) -> float:
    left = deadline - monotonic_ns()
    if left <= 0:
        raise TimeoutError("Controller exchange expired")
    return left / 1e9


class Link:
    def __init__(
        self,
        path: str,
        *,
        persistent: bool = False,
        exchange_us: int = 1_000_000,
        metrics: bool = False,
    ):
        if not 1 <= exchange_us <= 1_000_000:
            raise ValueError("Invalid controller exchange budget")
        self.path = path
        self.persistent = persistent
        self.budget_ns = exchange_us * 1000
        self.sock: socket.socket | None = None
        self.closed = False
        self.connections = 0
        self.exchanges = 0
        self.samples: list[tuple[int, int, int, int]] | None = [] if metrics else None
        self.buffer = bytearray()

    def close(self) -> None:
        self.closed = True
        self.disconnect()

    def disconnect(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None

    def inspect(self) -> Message:
        return dict(
            connections=self.connections,
            exchanges=self.exchanges,
            closed=self.closed,
            samples=self.samples.copy() if self.samples is not None else None,
        )

    def exchange(self, msg: Message, *, deadline_ns: int | None = None) -> Message:
        if self.closed:
            raise ConnectionError("Controller session closed")
        try:
            return self._exchange(msg, deadline_ns)
        except (OSError, ValueError, RecursionError) as error:
            self.close()
            raise ConnectionError("Controller exchange failed") from error
        finally:
            if not self.persistent:
                self.disconnect()

    def _exchange(self, msg: Message, deadline: int | None) -> Message:
        started = monotonic_ns()
        if deadline is None:
            deadline = started + (BIND_NS if msg["op"] == "bind" else self.budget_ns)
        elif started >= deadline:
            raise TimeoutError("Controller request expired in transit")
        self.exchanges += 1
        data = (
            json.dumps({**msg, "exchange_id": self.exchanges}, allow_nan=False).encode()
            + b"\n"
        )
        if len(data) > FRAME_BYTES:
            raise ValueError("Request too large")
        encoded = monotonic_ns()
        connecting = self.sock is None
        if self.sock is None:
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.settimeout(remaining(deadline))
            self.sock.connect(self.path)
            self.connections += 1
        sock = self.sock
        connected = monotonic_ns()
        sock.settimeout(remaining(deadline))
        sock.sendall(data)
        limit = 16 * 1024 * 1024 if msg["op"] == "inspect" else FRAME_BYTES
        self.buffer.clear()
        while len(self.buffer) < limit:
            sock.settimeout(remaining(deadline))
            chunk = sock.recv(min(16384, limit - len(self.buffer)))
            if not chunk:
                raise ConnectionError("Truncated controller frame")
            self.buffer.extend(chunk)
            if b"\n" in chunk:
                break
        if self.buffer.find(b"\n") != len(self.buffer) - 1:
            raise ValueError("Invalid controller frame")
        read = monotonic_ns()
        response = json.loads(self.buffer.decode("utf-8"))
        if not isinstance(response, dict):
            raise ValueError("Expected response object")
        key = response.pop("exchange_id", None)
        if not uint(key) or key != self.exchanges:
            raise ValueError("Mismatched controller reply")
        end = monotonic_ns()
        if end >= deadline:
            raise TimeoutError("Late reply")
        if self.samples is not None and len(self.samples) < 16384:
            self.samples.append(
                (
                    connected - encoded if connecting else 0,
                    encoded - started,
                    end - read,
                    end - started,
                )
            )
        return response


@dataclass(frozen=True, slots=True)
class Exchange:
    request: Message
    submitted_ns: int
    deadline_ns: int


@dataclass(frozen=True, slots=True)
class Result:
    exchange: Exchange
    response: Message | None


class LinkWorker:
    def __init__(self, link: Link, events: SimpleQueue[Message | Result | None]):
        self.link = link
        self.events = events
        self.requests: Queue[Exchange] = Queue(maxsize=1)
        self.thread = Thread(target=self.run, daemon=True)
        self.thread.start()

    def submit(self, request: Message, now: int) -> Exchange:
        item = Exchange(request, now, now + self.link.budget_ns)
        self.requests.put_nowait(item)
        return item

    def stop(self) -> None:
        self.requests.shutdown(immediate=True)

    def run(self) -> None:
        try:
            while True:
                try:
                    item = self.requests.get()
                except ShutDown:
                    return
                try:
                    response = self.link.exchange(
                        item.request, deadline_ns=item.deadline_ns
                    )
                except Exception:
                    self.events.put(Result(item, None))
                    return
                self.events.put(Result(item, response))
        finally:
            self.link.close()
