from collections import deque
from collections.abc import Callable
from queue import Empty, Queue, ShutDown
from threading import Lock, Thread
from time import monotonic_ns
from typing import Self

from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import uint
from cosi.kernel.observations import (
    Frame,
    Job,
    Proposal,
    Requirements,
    Snapshot,
    check_frame,
)
from cosi.kernel.resources import ResourceMap


class ObservationBuffer:
    def __init__(self, resources: ResourceMap, capacity: int):
        if not uint(capacity) or capacity == 0:
            raise ValueError("Positive capacity required")
        self.resources = resources
        self.capacity = capacity
        self._streams: dict[str, deque[Frame]] = {
            k: deque(maxlen=capacity)
            for k, v in resources.by_name.items()
            if v.mode == "observe"
        }
        self._lock = Lock()
        self._serial = 0

    def publish(self, frame: Frame) -> str:
        if reason := check_frame(frame):
            return reason
        with self._lock:
            frames = self._streams.get(frame.source)
            if frames is None:
                return "unknown_source"
            if frames:
                last = frames[-1]
                if last.sequence == frame.sequence:
                    return "duplicate" if last == frame else "conflict"
                if (
                    frame.sequence < last.sequence
                    or frame.captured_ns < last.captured_ns
                    or frame.received_ns < last.received_ns
                ):
                    return "out_of_order"
            frames.append(frame)
            return "accepted"

    def select(
        self,
        actor: str,
        requirements: Requirements,
        now_ns: int,
        *,
        after: int | None = None,
        fifo: bool = False,
    ) -> Snapshot | str:
        if not uint(now_ns) or (after is not None and not uint(after)):
            return "invalid_time"
        if (after is not None or fifo) and len(requirements.sources) != 1:
            raise ValueError("Sequence cursors require one stream")
        if requirements.history > self.capacity:
            return "insufficient_capacity"
        frames: list[Frame] = []
        newest: list[int] = []
        with self._lock:
            for name in requirements.sources:
                stream = self._streams.get(name)
                if stream is None:
                    return "unknown_source"
                resource = self.resources.by_name[name].resource
                if actor not in self.resources.readers.get(resource, ()):
                    return "refused"
                available = [f for f in stream if f.received_ns <= now_ns]
                if fifo and after is not None:
                    available = [f for f in available if f.sequence > after]
                if fifo and available:
                    available = [
                        f
                        for f in available
                        if now_ns - f.captured_ns < requirements.max_age_ns
                    ]
                    if not available:
                        return "stale"
                count = requirements.history
                if len(available) < count:
                    return "missing"
                series = available[:count] if fifo else available[-count:]
                if after is not None and series[-1].sequence <= after:
                    return "missing"
                gap = requirements.max_gap_ns
                if gap is not None and any(
                    b.captured_ns - a.captured_ns > gap
                    for a, b in zip(series, series[1:], strict=False)
                ):
                    return "gap"
                newest.append(series[-1].captured_ns)
                frames.extend(series)
            expires = min(newest) + requirements.max_age_ns
            if now_ns >= expires:
                return "stale"
            if max(newest) - min(newest) > requirements.max_skew_ns:
                return "skew"
            self._serial += 1
            return Snapshot(
                self._serial,
                self.resources.session,
                actor,
                now_ns,
                tuple(frames),
                expires,
            )


class InferenceWorker:
    def __init__(self, predict: Callable[[Snapshot], JointTarget]):
        self._predict = predict
        self._jobs: Queue[Job] = Queue(maxsize=1)
        self._results: Queue[Proposal | Exception] = Queue(maxsize=1)
        self._active: Job | None = None
        self._cancelled = False
        self._closed = False
        self._thread = Thread(target=self._run, daemon=True)
        self._thread.start()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        self._cancelled = True
        self._jobs.shutdown(immediate=True)
        self._thread.join(timeout=0.1)

    def submit(self, job: Job) -> bool:
        if self._closed or self._active is not None:
            return False
        self._active = job
        self._cancelled = False
        self._jobs.put_nowait(job)
        return True

    def cancel(self, job_id: int) -> bool:
        if self._active is None or self._active.id != job_id:
            return False
        self._cancelled = True
        return True

    def take(self, timeout: float = 0) -> Proposal | str | None:
        if self._active is None or self._closed:
            return None
        try:
            result = self._results.get(timeout=timeout)
        except Empty:
            return None
        self._active = None
        if self._cancelled:
            return "cancelled"
        if isinstance(result, Exception):
            raise RuntimeError("Inference failed") from result
        return result

    def _run(self) -> None:
        while True:
            try:
                job = self._jobs.get()
            except ShutDown:
                return
            started = monotonic_ns()
            try:
                action = self._predict(job.snapshot)
                if not isinstance(action, JointTarget):
                    raise TypeError("Expected a joint target")
                self._results.put_nowait(Proposal(job, started, monotonic_ns(), action))
            except Exception as exc:
                self._results.put_nowait(exc)
