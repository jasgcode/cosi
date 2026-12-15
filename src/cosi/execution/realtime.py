from dataclasses import asdict
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic_ns, sleep

from cosi.execution.link import Link
from cosi.execution.pack import Message, Pack
from cosi.kernel.authorization import uint


class Realtime:
    def __init__(self, pack: Pack, link: Link | None = None):
        self.link = link
        self.unknown = False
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

    def close(self) -> Message | None:
        self.requests.put(None)
        self.worker.join()
        trip = self.pack.watchdog.trip
        if trip is None:
            return None
        terminal = self.events[-1] if trip["running_id"] is not None else None
        return dict(event="closed", trip=trip, terminal=terminal)

    def disconnect(self) -> None:
        watchdog = self.pack.watchdog
        if not watchdog.timeout_ns or self.unknown:
            return
        if watchdog.trip is None:
            now = monotonic_ns()
            deadline = watchdog.due()
            reason = (
                "watchdog_expired"
                if deadline is not None and now >= deadline
                else "disconnected"
            )
            self.events.append(self.pack.trip(now, reason))
            self.request_stop()
        while (wait := self.advance()) is not None:
            sleep(wait)

    def due(self) -> int | None:
        if self.unknown:
            return None
        deadline = self.pack.watchdog.due()
        due = self.command_due()
        if due is None:
            return deadline
        return due if deadline is None else min(due, deadline)

    def command_due(self) -> int | None:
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
            report = self.pack.handle({"op": "advance", "now_ns": now})
            if report["event"] == "watchdog_expired":
                self.request_stop()
            if report["event"] in ("dispatch", "poll"):
                report = self.controller_step(report)
                if report["event"] == "running":
                    continue
            self.events.append(report)
        return None

    def invalidate(self) -> None:
        self.unknown = True
        if self.link:
            self.link.close()

    def request_stop(self) -> None:
        running = self.pack.running
        if not self.link or not running or running.due_ns >= running.end_ns:
            return
        cmd = self.pack.seen[running.id]
        try:
            ack = self.link.exchange(
                dict(
                    op="cancel",
                    session=cmd.session,
                    resource=cmd.resource,
                    generation=cmd.generation,
                    id=cmd.id,
                )
            )
            if ack.get("event") != "lost" and (
                ack.get("event") not in ("cancelling", "already_terminal")
                or not uint(ack.get("id"))
                or ack["id"] != cmd.id
            ):
                raise ValueError
        except OSError, ValueError:
            self.invalidate()
            self.events.append(
                dict(event="controller_unknown", id=cmd.id, at_ns=monotonic_ns())
            )

    def controller_step(self, step: Message) -> Message:
        assert self.link
        key = step["id"]
        cmd = self.pack.seen[key]
        dispatch = step["event"] == "dispatch"
        request = (
            dict(
                op="start",
                command=asdict(cmd),
                start_before_ns=self.pack.watchdog.due(),
            )
            if dispatch
            else dict(op="poll", id=key)
        )
        try:
            report = self.link.exchange(request)
            now = monotonic_ns()
            if not uint(report.get("id")) or report["id"] != key:
                raise ValueError
            event = report["event"]
            if not dispatch and event == "running":
                assert self.pack.running
                if (
                    not uint(report["due_ns"])
                    or not self.pack.now_ns < report["due_ns"] <= cmd.expires_ns
                ):
                    raise ValueError
                self.pack.running.due_ns = report["due_ns"]
                return report
            at = report["at_ns"]
            if not uint(at) or at > now:
                raise ValueError
            if dispatch:
                if event == "started":
                    if (
                        at < self.pack.now_ns
                        or at + cmd.hold_ns + self.pack.config.execution_reserve_ns
                        > cmd.expires_ns
                    ):
                        raise ValueError
                    self.pack.start(cmd, at)
                elif event not in (
                    "expired",
                    "insufficient_reserve",
                    "insufficient_time",
                    "supervision_elapsed",
                    "stale_generation",
                ):
                    raise ValueError
            elif event in ("completed", "overrun", "preempted"):
                running = self.pack.running
                if running is None:
                    raise ValueError
                end = running.end_ns
                start = end - cmd.hold_ns
                cutoff = min(cmd.expires_ns, start + self.pack.config.max_hold_ns)
                excess = max(0, at - cutoff)
                if at < end:
                    if not running.due_ns <= at or event != "preempted":
                        raise ValueError
                elif event != ("overrun" if excess else "completed"):
                    raise ValueError
                if (
                    not uint(report.get("overrun_ns", 0))
                    or report.get("overrun_ns", 0) != excess
                ):
                    raise ValueError
                self.pack.running = None
            else:
                raise ValueError
            return {**report, "occurred_at_ns": at, "observed_at_ns": now}
        except OSError, ValueError, KeyError:
            self.invalidate()
            return dict(event="controller_unknown", id=key, at_ns=monotonic_ns())

    def handle(self, msg: Message) -> Message:
        match msg:
            case {"op": "inspect"} if len(msg) == 1:
                return {
                    **self.pack.inspect(monotonic_ns()),
                    "events": self.events.copy(),
                    **({"transport": self.link.inspect()} if self.link else {}),
                }
            case _ if self.unknown:
                return dict(event="controller_unknown", at_ns=monotonic_ns())
            case {"op": "receive"} if "now_ns" not in msg:
                delay = msg.pop("delay_ns", 0)
                now = monotonic_ns()
                if not uint(delay) or not uint(now + delay):
                    raise ValueError
                result = self.pack.handle({**msg, "now_ns": now})
                if result["event"] == "received":
                    self.release = now + delay
                return result
            case {"op": "retire" | "cancel" | "heartbeat"} if "now_ns" not in msg:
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
                self.disconnect()
                return
            self.advance()
            try:
                reply: Message = self.handle(msg)
            except ValueError, TypeError, OverflowError:
                reply = {"event": "invalid_message"}
            if self.link and reply.get("event") == "retired":
                request = {k: v for k, v in msg.items() if k != "now_ns"}
                try:
                    ack = self.link.exchange(request)
                    if not uint(ack.get("generation")) or any(
                        ack.get(k) != reply[k]
                        for k in ("event", "session", "resource", "generation")
                    ):
                        raise ValueError
                    reply["at_ns"] = monotonic_ns()
                except OSError, ValueError:
                    self.invalidate()
                    reply = dict(event="controller_unknown", at_ns=monotonic_ns())
            if (
                reply.get("event") in ("cancelling", "draining")
                or reply is self.pack.watchdog.trip
            ):
                self.request_stop()
                if self.unknown:
                    reply = dict(event="controller_unknown", at_ns=monotonic_ns())
            if reply is self.pack.watchdog.trip:
                self.events.append(reply)
            self.replies.put(reply)
