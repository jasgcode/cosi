from dataclasses import asdict
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic_ns, sleep

from cosi.execution.link import Exchange, Link, LinkWorker, Result
from cosi.execution.pack import Message, Pack
from cosi.kernel.authorization import uint


class Realtime:
    def __init__(
        self, pack: Pack, link: Link | None = None, *, async_ipc: bool = False
    ):
        self.link = link
        self.unknown = False
        self.pack = pack
        self.release = 0
        self.events: list[Message] = []
        self.requests: SimpleQueue[Message | Result | None] = SimpleQueue()
        self.io = LinkWorker(link, self.requests) if async_ipc and link else None
        self.pack.asynchronous = self.io is not None
        self.in_flight: Exchange | None = None
        self.stop_requested: int | None = None
        self.stop_sent: int | None = None
        self.replies: SimpleQueue[Message] = SimpleQueue()
        self.worker = Thread(target=self.run, daemon=True)
        self.worker.start()

    def exchange(self, message: Message) -> Message:
        self.requests.put(message)
        return self.replies.get(timeout=5)

    def close(self) -> Message | None:
        self.requests.put(None)
        self.worker.join()
        if self.io:
            self.io.stop()
            self.io.thread.join(timeout=1.1)
        trip = self.pack.watchdog.trip
        if trip is None:
            return None
        active = (
            trip["running_id"] is not None or trip.get("dispatching_id") is not None
        )
        terminal = self.events[-1] if active else None
        return dict(event="closed", trip=trip, terminal=terminal)

    def disconnect(self) -> None:
        watchdog = self.pack.watchdog
        if not watchdog.timeout_ns or self.unknown:
            self.pack.pending = None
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
            if self.io is None:
                sleep(wait)
                continue
            try:
                result = self.requests.get(timeout=wait)
            except Empty:
                continue
            if isinstance(result, Result):
                self.advance()
                self.complete(result)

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
        if self.in_flight:
            end = self.in_flight.deadline_ns
            return min(end, pending.expires_ns) if pending else end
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
            if self.in_flight:
                deadline = self.pack.watchdog.due()
                if deadline is not None and now >= deadline:
                    self.events.append(self.pack.trip(now, "watchdog_expired"))
                    self.request_stop()
                elif now >= self.in_flight.deadline_ns:
                    self.invalidate()
                elif self.pack.pending and now >= self.pack.pending.expires_ns:
                    self.pack.now_ns = now
                    expired = self.pack.pending
                    self.pack.pending = None
                    self.events.append(dict(event="expired", id=expired.id, at_ns=now))
                continue
            report = self.pack.handle({"op": "advance", "now_ns": now})
            if report["event"] == "watchdog_expired":
                self.request_stop()
            if report["event"] in ("dispatch", "poll"):
                outcome = self.controller_step(report)
                if outcome is None or outcome["event"] == "running":
                    continue
                report = outcome
            self.events.append(report)
        return None

    def invalidate(self) -> None:
        self.unknown = True
        if self.io:
            self.io.stop()
            if self.in_flight:
                request = self.in_flight.request
                key = request.get("id", request.get("command", {}).get("id"))
                self.events.append(
                    dict(event="controller_unknown", id=key, at_ns=monotonic_ns())
                )
                self.in_flight = None
            self.pack.pending = None
        elif self.link:
            self.link.close()

    def request_stop(self) -> None:
        running = self.pack.running
        if not self.link or self.unknown or not self.pack.config.preempt_latency_ns:
            return
        if self.io and self.pack.dispatching:
            self.stop_requested = self.pack.dispatching.id
            return
        if running is None:
            return
        if self.io:
            self.stop_requested = running.id
            if self.in_flight or self.stop_sent == running.id:
                return
        elif running.due_ns >= running.end_ns:
            return
        cmd = self.pack.seen[running.id]
        request = dict(
            op="cancel",
            session=cmd.session,
            resource=cmd.resource,
            generation=cmd.generation,
            id=cmd.id,
        )
        if self.io:
            now = monotonic_ns()
            running.due_ns = min(
                running.end_ns, now + self.pack.config.preempt_latency_ns
            )
            self.in_flight = self.io.submit(request, now)
            self.stop_sent = cmd.id
            return
        try:
            self.check_stop(self.link.exchange(request), cmd.id)
        except OSError, ValueError:
            self.invalidate()
            self.events.append(
                dict(event="controller_unknown", id=cmd.id, at_ns=monotonic_ns())
            )

    @staticmethod
    def check_stop(ack: Message, key: int) -> None:
        if ack.get("event") != "lost" and (
            ack.get("event") not in ("cancelling", "already_terminal")
            or not uint(ack.get("id"))
            or ack["id"] != key
        ):
            raise ValueError

    @staticmethod
    def check_retirement(ack: Message, request: Message) -> None:
        if (
            ack.get("event") != "retired"
            or not uint(ack.get("generation"))
            or any(
                ack.get(k) != request[k] for k in ("session", "resource", "generation")
            )
        ):
            raise ValueError

    def complete(self, result: Result) -> None:
        if self.unknown:
            return
        item = result.exchange
        request = item.request
        response = result.response
        if (
            item is not self.in_flight
            or response is None
            or monotonic_ns() >= item.deadline_ns
        ):
            self.invalidate()
            return
        try:
            match request["op"]:
                case "cancel":
                    self.check_stop(response, request["id"])
                case "retire":
                    self.check_retirement(response, request)
                    self.pack.retirement_confirmed = self.pack.watchdog.trip is None
                case _:
                    event = self.apply_report(request, response, item.submitted_ns)
                    if event["event"] != "running":
                        self.events.append(event)
                    self.pack.dispatching = None
        except KeyError, ValueError, TypeError:
            self.invalidate()
            return
        self.in_flight = None
        if self.pack.running and self.stop_requested == self.pack.running.id:
            self.request_stop()

    def controller_step(self, step: Message) -> Message | None:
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
        if self.io:
            self.in_flight = self.io.submit(request, self.pack.now_ns)
            return None
        try:
            return self.apply_report(
                request, self.link.exchange(request), self.pack.now_ns
            )
        except OSError, ValueError, KeyError:
            self.invalidate()
            return dict(event="controller_unknown", id=key, at_ns=monotonic_ns())

    def apply_report(
        self, request: Message, report: Message, submitted_ns: int
    ) -> Message:
        dispatch = request["op"] == "start"
        key = request["command"]["id"] if dispatch else request["id"]
        cmd = self.pack.seen[key]
        now = monotonic_ns()
        if not uint(report.get("id")) or report["id"] != key:
            raise ValueError
        event = report["event"]
        if not dispatch and event == "running":
            assert self.pack.running
            if (
                not uint(report["due_ns"])
                or not submitted_ns < report["due_ns"] <= cmd.expires_ns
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
                    at < submitted_ns
                    or (
                        request["start_before_ns"] is not None
                        and at >= request["start_before_ns"]
                    )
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
                if (
                    at < running.due_ns
                    or event != "preempted"
                    or (self.io and self.stop_sent != key)
                ):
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

    def handle(self, msg: Message) -> Message:
        match msg:
            case {"op": "inspect"} if len(msg) == 1:
                log = self.pack.inspect(monotonic_ns())
                log["events"] = self.events.copy()
                if self.link:
                    transport = self.link.inspect()
                    if self.io:
                        transport["in_flight"] = (
                            self.in_flight.request["op"] if self.in_flight else None
                        )
                        transport["closed"] = self.unknown or transport["closed"]
                    log["transport"] = transport
                return log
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
            if isinstance(msg, Result):
                self.complete(msg)
                continue
            try:
                reply: Message = self.handle(msg)
            except ValueError, TypeError, OverflowError:
                reply = {"event": "invalid_message"}
            if self.io and reply.get("event") == "retiring" and self.in_flight is None:
                self.in_flight = self.io.submit(msg, self.pack.now_ns)
            if self.link and self.io is None and reply.get("event") == "retired":
                try:
                    self.check_retirement(self.link.exchange(msg), msg)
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
