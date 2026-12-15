import json
import socket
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
            samples=self.samples,
        )

    def exchange(self, msg: Message) -> Message:
        if self.closed:
            raise ConnectionError("Controller session closed")
        try:
            return self._exchange(msg)
        except (OSError, ValueError, RecursionError) as error:
            self.close()
            raise ConnectionError("Controller exchange failed") from error
        finally:
            if not self.persistent:
                self.disconnect()

    def _exchange(self, msg: Message) -> Message:
        started = monotonic_ns()
        deadline = started + (BIND_NS if msg["op"] == "bind" else self.budget_ns)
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
