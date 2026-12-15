from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from threading import RLock
from typing import Any
from weakref import WeakValueDictionary

from cosi.kernel.authorization import uint
from cosi.kernel.observations import Frame, Requirements, check_frame
from cosi.kernel.resources import ResourceMap

MAX_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Layout:
    width: int
    height: int
    encoding: str
    stride: int
    big_endian: bool = False
    optical_frame: str = "camera_optical"

    def __post_init__(self) -> None:
        bpp = {"rgb8": 3, "16UC1": 2}.get(self.encoding)
        if (
            not bpp
            or not all(
                uint(n) and n > 0 for n in (self.width, self.height, self.stride)
            )
            or self.stride < self.width * bpp
            or self.size > MAX_BYTES
            or not self.optical_frame
            or type(self.big_endian) is not bool
        ):
            raise ValueError("Invalid image layout")

    @property
    def size(self) -> int:
        return self.stride * self.height


@dataclass(frozen=True, slots=True)
class Reference:
    session: str
    source: str
    slot: int
    version: int
    bank: object


@dataclass(frozen=True, slots=True)
class Ticket:
    frame: Frame
    ref: Reference


@dataclass(frozen=True, slots=True)
class Image:
    frame: Frame
    ref: Reference
    layout: Layout
    pixels: memoryview


class _Pin:
    def __init__(self, pool: PythonPool, slot: int):
        self.pool = pool
        self.slot = slot
        with pool.lock:
            pool.pins[slot] += 1

    def release(self) -> None:
        with self.pool.lock:
            self.pool.pins[self.slot] -= 1

    def view(self) -> memoryview:
        return memoryview(self.pool.data[self.slot]).toreadonly()


class PythonPool:
    def __init__(self, capacity: int, size: int):
        self.data = [bytearray(size) for _ in range(capacity)]
        self.pins = [0] * capacity
        self.order = list(range(capacity))
        self.latest = None
        self.lock = RLock()

    def reserve(self) -> int | None:
        with self.lock:
            for slot in self.order:
                if slot != self.latest and not self.pins[slot]:
                    self.order.remove(slot)
                    return slot
        return None

    def write(self, slot: int, pixels: bytes) -> None:
        memoryview(self.data[slot])[:] = pixels

    def finish(self, slot: int, accepted: bool) -> None:
        if accepted:
            self.order.append(slot)
            self.latest = slot
        else:
            self.order.insert(0, slot)

    def pin(self, slot: int) -> _Pin:
        return _Pin(self, slot)

    def owned(self, slot: int) -> bytes:
        return bytes(self.data[slot])


@cache
def rust_pool(build: str) -> Any:
    target = Path(os.environ.get("CARGO_TARGET_DIR", "target"))
    path = target / build / "libcosi_camera.so"
    if not path.is_file():
        raise RuntimeError("Build cosi-camera first")
    spec = importlib.util.spec_from_file_location("cosi_camera", path)
    if not spec or not spec.loader:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Pool


class _Grant:
    def __init__(self, count: int, lock: RLock):
        self.remaining = count
        self.lock = lock


class _Export:
    def __init__(self, grant: _Grant, data: memoryview | bytes | _Pin):
        self.grant = grant
        self.data = data

    def __buffer__(self, flags: int) -> memoryview:
        if isinstance(self.data, _Pin):
            return self.data.view()
        return memoryview(self.data)

    def __release_buffer__(self, view: memoryview) -> None:
        with self.grant.lock:
            if isinstance(self.data, (memoryview, _Pin)):
                self.data.release()
            self.data = b""
            self.grant.remaining -= 1


class CameraBank:
    def __init__(
        self,
        resources: ResourceMap,
        layouts: dict[str, Layout],
        capacity: int,
        engine: str,
        mode: str,
    ):
        if (
            not uint(capacity)
            or not 2 <= capacity <= 256
            or not layouts
            or sum(v.size for v in layouts.values()) * capacity > 512 * 1024 * 1024
        ):
            raise ValueError("Invalid camera pool size")
        if engine not in ("python", "rust") or mode not in ("copy", "borrow"):
            raise ValueError("Unknown camera configuration")
        if any(
            k not in resources.by_name or resources.by_name[k].mode != "observe"
            for k in layouts
        ):
            raise ValueError("Undeclared observation source")
        self.resources = resources
        self.layouts = dict(layouts)
        self.capacity = capacity
        self.mode = mode
        pool = (
            PythonPool
            if engine == "python"
            else rust_pool(os.environ.get("COSI_CAMERA_BUILD", "release"))
        )
        self._pools = {k: pool(capacity, v.size) for k, v in layouts.items()}
        self._history: dict[str, list[Ticket]] = {k: [] for k in layouts}
        self._writing: dict[str, Ticket] = {}
        self._filling: set[str] = set()
        self._readers: WeakValueDictionary[str, _Grant] = WeakValueDictionary()
        self._identity = object()
        self._version = 0
        self._lock = RLock()

    def reserve(self, frame: Frame) -> Ticket | str:
        if error := check_frame(frame):
            return error
        source = frame.source
        with self._lock:
            if source not in self._pools:
                return "unknown_source"
            if source in self._writing:
                return "busy"
            history = self._history[source]
            if history:
                last = history[-1].frame
                if frame.sequence == last.sequence:
                    return "duplicate"
                if (
                    frame.sequence < last.sequence
                    or frame.captured_ns < last.captured_ns
                    or frame.received_ns < last.received_ns
                ):
                    return "out_of_order"
            slot = self._pools[source].reserve()
            if slot is None:
                return "full"
            history[:] = [t for t in history if t.ref.slot != slot]
            self._version += 1
            ref = Reference(
                self.resources.session, source, slot, self._version, self._identity
            )
            ticket = Ticket(frame, ref)
            self._writing[source] = ticket
            return ticket

    def abort(self, ticket: Ticket) -> str:
        source = ticket.ref.source
        with self._lock:
            if self._writing.get(source) is not ticket or source in self._filling:
                return "invalid_ticket"
            self._pools[source].finish(ticket.ref.slot, False)
            del self._writing[source]
            return "aborted"

    def commit(self, ticket: Ticket, pixels: bytes) -> str:
        source = ticket.ref.source
        with self._lock:
            if self._writing.get(source) is not ticket or source in self._filling:
                return "invalid_ticket"
            if (
                not isinstance(pixels, bytes)
                or len(pixels) != self.layouts[source].size
            ):
                self.abort(ticket)
                return "size"
            self._filling.add(source)
        pool = self._pools[source]
        complete = False
        try:
            pool.write(ticket.ref.slot, pixels)
            complete = True
        finally:
            with self._lock:
                pool.finish(ticket.ref.slot, complete)
                if complete:
                    self._history[source].append(ticket)
                self._filling.remove(source)
                del self._writing[source]
        return "accepted"

    def publish(self, frame: Frame, pixels: bytes) -> str:
        ticket = self.reserve(frame)
        return ticket if isinstance(ticket, str) else self.commit(ticket, pixels)

    def resolve(self, ref: Reference) -> Frame | str:
        with self._lock:
            for ticket in self._history.get(ref.source, ()):
                if ticket.ref == ref:
                    return ticket.frame
            return "stale_reference"

    def select(
        self, actor: str, req: Requirements, now_ns: int, *, after: int | None = None
    ) -> tuple[Image, ...] | str:
        if not uint(now_ns) or (after is not None and not uint(after)):
            return "invalid_time"
        if req.history > self.capacity:
            return "insufficient_capacity"
        with self._lock:
            if (active := self._readers.get(actor)) and active.remaining:
                return "busy"
            selected = []
            times = []
            for source in req.sources:
                if source not in self._pools:
                    return "unknown_source"
                resource = self.resources.by_name[source].resource
                if actor not in self.resources.readers.get(resource, ()):
                    return "refused"
                series = [
                    t for t in self._history[source] if t.frame.received_ns <= now_ns
                ][-req.history :]
                if len(series) < req.history or (
                    after is not None and series[-1].frame.sequence <= after
                ):
                    return "missing"
                gap = req.max_gap_ns
                if gap is not None and any(
                    b.frame.captured_ns - a.frame.captured_ns > gap
                    for a, b in zip(series, series[1:], strict=False)
                ):
                    return "gap"
                selected.extend(series)
                times.append(series[-1].frame.captured_ns)
            if now_ns - min(times) >= req.max_age_ns:
                return "stale"
            if max(times) - min(times) > req.max_skew_ns:
                return "skew"
            grant = _Grant(len(selected), self._lock)
            self._readers[actor] = grant
            pins = [self._pools[t.ref.source].pin(t.ref.slot) for t in selected]
        try:
            return tuple(
                Image(
                    t.frame,
                    t.ref,
                    self.layouts[t.ref.source],
                    memoryview(
                        _Export(
                            grant,
                            self._pools[t.ref.source].owned(t.ref.slot)
                            if self.mode == "copy"
                            else pin,
                        )
                    ),
                )
                for t, pin in zip(selected, pins, strict=True)
            )
        finally:
            if self.mode == "copy":
                for pin in pins:
                    pin.release()
