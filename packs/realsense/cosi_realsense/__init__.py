from collections.abc import Mapping
from dataclasses import dataclass
from threading import RLock
from types import MappingProxyType

from cosi.execution.camera import CameraBank, Layout
from cosi.kernel.authorization import uint
from cosi.kernel.observations import Frame, Requirements
from cosi.kernel.resources import Cell

from .binding import (
    Binding,
    Calibration,
    Packet,
    RealSense,
    Timing,
    authorize,
    describe,
)

__all__ = [
    "Binding",
    "Calibration",
    "Cameras",
    "Image",
    "Packet",
    "RealSense",
    "Stamp",
    "bind",
]


@dataclass(frozen=True, slots=True)
class Stamp:
    sequence: int
    source_ns: int
    received_ns: int
    captured_ns: int | None
    timing: Timing
    publication: int | None
    publication_gap: int | None


@dataclass(frozen=True, slots=True)
class Image:
    source: str
    stamp: Stamp
    layout: Layout
    pixels: memoryview


def _stamp(
    row: Packet, timing: Timing, previous: Stamp | None, last_publication: int | None
) -> Stamp:
    capture = row.captured_ns
    if (
        not uint(row.source_ns)
        or not uint(row.received_ns)
        or (capture is not None and (not uint(capture) or capture > row.received_ns))
        or (timing == "capture" and capture is None)
    ):
        raise ValueError("invalid or unmapped capture clock")
    if previous and (
        row.source_ns < previous.source_ns
        or row.received_ns < previous.received_ns
        or (
            capture is not None
            and previous.captured_ns is not None
            and capture < previous.captured_ns
        )
    ):
        raise ValueError("clock regressed")
    number = row.publication
    gap = None
    if number is not None:
        if not uint(number) or (
            last_publication is not None and number <= last_publication
        ):
            raise ValueError("invalid publication sequence")
        if previous and previous.publication is not None:
            gap = number - previous.publication - 1
    return Stamp(
        previous.sequence + 1 if previous else 1,
        row.source_ns,
        row.received_ns,
        capture,
        timing,
        number,
        gap,
    )


class Cameras:
    def __init__(self, bank: CameraBank, bindings: dict[str, Binding], timing: Timing):
        self.bindings = MappingProxyType(bindings)
        self._bank = bank
        self._timing = timing
        self._last: dict[str, Stamp] = {}
        self._publications: dict[str, int] = {}
        self._slots: dict[tuple[str, int], Stamp] = {}
        self._disconnected: set[str] = set()
        self._lock = RLock()

    def disconnect(self, role: str) -> None:
        with self._lock:
            self._disconnected.add(role)

    def publish(self, source: str, row: Packet) -> str:
        with self._lock:
            binding = self.bindings[source]
            if binding.role in self._disconnected:
                raise ValueError("disconnected device requires rebinding")
            try:
                binding.check(row)
                stamp = _stamp(
                    row,
                    self._timing,
                    self._last.get(source),
                    self._publications.get(source),
                )
            except ValueError:
                self.disconnect(binding.role)
                raise
            self._last[source] = stamp
            if stamp.publication is not None:
                self._publications[source] = stamp.publication
            at = stamp.received_ns if self._timing == "receipt" else stamp.captured_ns
            assert at is not None
            ticket = self._bank.reserve(
                Frame(source, stamp.sequence, at, stamp.received_ns, 0)
            )
            if isinstance(ticket, str):
                return ticket
            result = self._bank.commit(ticket, row.pixels)
            if result == "accepted":
                self._slots[source, ticket.ref.slot] = stamp
            return result

    def select(
        self, actor: str, requirements: Requirements, now_ns: int
    ) -> tuple[Image, ...] | str:
        with self._lock:
            if any(
                s in self.bindings and self.bindings[s].role in self._disconnected
                for s in requirements.sources
            ):
                return "disconnected"
            images = self._bank.select(actor, requirements, now_ns)
            if isinstance(images, str):
                return images
            return tuple(
                Image(
                    i.ref.source,
                    self._slots[i.ref.source, i.ref.slot],
                    i.layout,
                    i.pixels,
                )
                for i in images
            )


def bind(
    cell: Cell,
    actor: str,
    devices: Mapping[str, RealSense],
    first: Mapping[str, Packet],
    *,
    expected_layouts: Mapping[str, Layout] | None = None,
    timing: Timing = "capture",
    capacity: int = 8,
    engine: str = "python",
    mode: str = "copy",
) -> Cameras:
    authorize(cell, actor, devices)
    if timing not in ("capture", "receipt"):
        raise ValueError("invalid timing")
    bindings = describe(devices, first)
    layouts = {k: v.layout for k, v in bindings.items()}
    for source, expected in (expected_layouts or {}).items():
        if layouts.get(source) != expected:
            raise ValueError(f"unexpected layout for {source}")
    bank = CameraBank(
        cell.resources,
        layouts,
        capacity,
        engine,
        mode,
    )
    cameras = Cameras(bank, bindings, timing)
    for source, row in first.items():
        if (result := cameras.publish(source, row)) != "accepted":
            raise ValueError(f"cannot buffer {source}: {result}")
    return cameras
