from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic_ns

from cosi.execution.pack import Message, Pack
from cosi.kernel.authorization import uint


class Realtime:
    def __init__(self, pack: Pack):
        self.pack = pack
        self.release = 0
        self.events: list[Message] = []
        self.requests: SimpleQueue[Message | None] = SimpleQueue()
        self.replies: SimpleQueue[Message] = SimpleQueue()
        self.worker = Thread(target=self.run, daemon=True)
        self.worker.start()

    def exchange(self, message: Message) -> Message:
        self.requests.put(message)
        return self.replies.get(timeout=5)

    def close(self) -> None:
        self.requests.put(None)
        self.worker.join()

    def due(self) -> int | None:
        pending = self.pack.pending
        if self.pack.running:
            end = self.pack.running.due_ns
            return min(end, pending.expires_ns) if pending else end
        if pending:
            return min(pending.expires_ns, max(self.release, pending.not_before_ns))
        return None

    def advance(self) -> float | None:
        while (due := self.due()) is not None:
            now = monotonic_ns()
            if now < due:
                return min((due - now) / 1e9, 60.0)
            self.events.append(self.pack.handle({"op": "advance", "now_ns": now}))
        return None

    def handle(self, msg: Message) -> Message:
        match msg:
            case {"op": "inspect"} if len(msg) == 1:
                return {
                    **self.pack.inspect(monotonic_ns()),
                    "events": self.events.copy(),
                }
            case {"op": "receive"} if "now_ns" not in msg:
                delay = msg.pop("delay_ns", 0)
                now = monotonic_ns()
                if not uint(delay) or not uint(now + delay):
                    raise ValueError
                result = self.pack.handle({**msg, "now_ns": now})
                if result["event"] == "received":
                    self.release = now + delay
                return result
            case {"op": "retire" | "cancel"} if "now_ns" not in msg:
                return self.pack.handle({**msg, "now_ns": monotonic_ns()})
            case _:
                raise ValueError

    def run(self) -> None:
        while True:
            try:
                msg = self.requests.get(timeout=self.advance())
            except Empty:
                continue
            if msg is None:
                return
            self.advance()
            try:
                reply = self.handle(msg)
            except ValueError, TypeError, OverflowError:
                reply = {"event": "invalid_message"}
            self.replies.put(reply)
