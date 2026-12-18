from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from typing import Literal

from cosi.execution.camera import Layout
from cosi.kernel.resources import Cell, check_access

TOPICS = {
    "rgb": "color/image_raw",
    "depth": "depth/image_rect_raw",
    "depth_aligned": "aligned_depth_to_color/image_raw",
}

type Timing = Literal["capture", "receipt"]


@dataclass(frozen=True, slots=True)
class RealSense:
    serial: str
    namespace: str
    streams: tuple[str, ...] = ("rgb", "depth")

    def __post_init__(self) -> None:
        if not isinstance(self.serial, str) or not self.serial.strip():
            raise ValueError("missing serial")
        if not self.namespace.startswith("/") or any(
            not part.isidentifier() for part in self.namespace[1:].split("/")
        ):
            raise ValueError("expected absolute camera namespace")
        if (
            not self.streams
            or len(set(self.streams)) != len(self.streams)
            or set(self.streams).difference(TOPICS)
        ):
            raise ValueError("invalid stream selection")
        if "depth_aligned" in self.streams and "rgb" not in self.streams:
            raise ValueError("aligned depth requires rgb")

    def topic(self, stream: str) -> str:
        return f"{self.namespace}/{TOPICS[stream]}"


@dataclass(frozen=True, slots=True)
class Calibration:
    k: tuple[float, ...]
    model: str
    d: tuple[float, ...]
    r: tuple[float, ...] = ()
    p: tuple[float, ...] = ()

    def validate(self) -> None:
        if (
            len(self.k) != 9
            or self.k[0] <= 0
            or self.k[4] <= 0
            or self.k[8] != 1
            or not self.model
            or len(self.r) not in (0, 9)
            or len(self.p) not in (0, 12)
            or not all(isfinite(v) for v in self.k + self.d + self.r + self.p)
        ):
            raise ValueError("invalid camera calibration")


@dataclass(frozen=True, slots=True, kw_only=True)
class Packet:
    serial: str
    topic: str
    publisher: str
    layout: Layout
    calibration: Calibration
    pixels: bytes
    source_ns: int
    received_ns: int
    captured_ns: int | None = None
    clock_id: str = "ros"
    publishers: int = 1
    publication: int | None = None
    depth_unit_m: float | None = None
    firmware: str = ""


@dataclass(frozen=True, slots=True)
class Binding:
    role: str
    serial: str
    topic: str
    publisher: str
    layout: Layout
    calibration: Calibration
    clock_id: str
    depth_unit_m: float | None
    firmware: str

    def check(self, row: Packet) -> None:
        if row.serial != self.serial:
            raise ValueError("unexpected device serial")
        if row.topic != self.topic:
            raise ValueError("unexpected topic")
        if (
            type(row.publishers) is not int
            or row.publishers != 1
            or not isinstance(row.publisher, str)
            or not row.publisher.strip()
            or row.publisher != self.publisher
        ):
            raise ValueError("ambiguous or changed publisher")
        if row.layout != self.layout:
            raise ValueError("layout changed")
        if not isinstance(row.pixels, bytes) or len(row.pixels) != self.layout.size:
            raise ValueError("invalid payload size")
        if row.calibration != self.calibration or row.firmware != self.firmware:
            raise ValueError("calibration or firmware changed")
        if row.depth_unit_m != self.depth_unit_m:
            raise ValueError("depth unit changed")
        if (
            not isinstance(row.clock_id, str)
            or not row.clock_id.strip()
            or row.clock_id != self.clock_id
        ):
            raise ValueError("invalid or changed clock")


def authorize(cell: Cell, actor: str, devices: Mapping[str, RealSense]) -> None:
    if not devices or not actor or not cell.resources.session:
        raise ValueError("missing devices, reader or session")
    if len({d.serial for d in devices.values()}) != len(devices) or len(
        {d.namespace for d in devices.values()}
    ) != len(devices):
        raise ValueError("duplicate device serial or namespace")
    for role, device in devices.items():
        if not role or "." in role:
            raise ValueError("invalid camera role")
        for stream in device.streams:
            source = f"{role}.{stream}"
            access = check_access(cell, source, actor, "observe")
            if access.outcome != "allowed" or access.resource != role:
                raise PermissionError(f"cannot observe {source}")


def describe(
    devices: Mapping[str, RealSense], first: Mapping[str, Packet]
) -> dict[str, Binding]:
    bindings = {}
    for role, device in devices.items():
        for stream in device.streams:
            source = f"{role}.{stream}"
            if source not in first:
                raise ValueError(f"missing {source}")
            row = first[source]
            layout = row.layout
            if layout.encoding != ("rgb8" if stream == "rgb" else "16UC1"):
                raise ValueError("unexpected encoding")
            unit = row.depth_unit_m
            if stream == "rgb":
                if unit is not None:
                    raise ValueError("unexpected rgb unit")
            elif (
                unit is None
                or type(unit) not in (float, int)
                or not isfinite(unit)
                or unit <= 0
            ):
                raise ValueError("invalid depth unit")
            if not isinstance(row.calibration, Calibration):
                raise ValueError("missing calibration")
            row.calibration.validate()
            binding = Binding(
                role,
                device.serial,
                device.topic(stream),
                row.publisher,
                layout,
                row.calibration,
                row.clock_id,
                unit,
                row.firmware,
            )
            binding.check(row)
            bindings[source] = binding
        if "depth_aligned" in device.streams:
            rgb = bindings[f"{role}.rgb"]
            aligned = bindings[f"{role}.depth_aligned"]
            if (
                rgb.layout.width != aligned.layout.width
                or rgb.layout.height != aligned.layout.height
                or rgb.layout.optical_frame != aligned.layout.optical_frame
                or rgb.calibration != aligned.calibration
            ):
                raise ValueError("aligned depth does not match color geometry")
    if set(first) != set(bindings):
        raise ValueError("unexpected source")
    return bindings
