from collections.abc import Generator, Iterator, Mapping
from contextlib import contextmanager
from importlib import import_module
from math import isfinite
from time import monotonic, monotonic_ns
from typing import Any, Literal

from cosi.execution.camera import Layout
from cosi.kernel.resources import Cell

from . import Calibration, Cameras, Packet, RealSense, bind
from .binding import authorize


def _stamp(message: Any) -> int:
    stamp = message.header.stamp
    if not 0 <= stamp.nanosec < 1_000_000_000 or stamp.sec < 0:
        raise ValueError("invalid ROS clock")
    return stamp.sec * 1_000_000_000 + stamp.nanosec


def _publisher(
    node: Any, topic: str, namespace: str, info: dict[str, Any]
) -> tuple[str, str]:
    endpoints = node.get_publishers_info_by_topic(topic)
    if len(endpoints) != 1:
        raise ValueError(f"ambiguous publisher on {topic}")
    endpoint = endpoints[0]
    name = f"{endpoint.node_namespace.rstrip('/')}/{endpoint.node_name}"
    gid = info.get("publisher_gid")
    if (
        not gid
        or not any(gid["data"])
        or name != namespace
        or not any(endpoint.endpoint_gid)
    ):
        raise ValueError(f"unexpected publisher on {topic}")
    return bytes(gid["data"]).hex(), bytes(endpoint.endpoint_gid).hex()


def _packet(
    device: Any,
    topic: str,
    image: Any,
    cal: Any,
    gid: str,
    publication: int | None,
    received_ns: int,
) -> Packet:
    if (
        image.header.frame_id != cal.header.frame_id
        or image.width != cal.width
        or image.height != cal.height
        or image.is_bigendian not in (0, 1)
    ):
        raise ValueError("camera calibration does not match image")
    return Packet(
        serial=device.serial_number,
        firmware=device.firmware_version,
        topic=topic,
        publisher=gid,
        layout=Layout(
            image.width,
            image.height,
            image.encoding,
            image.step,
            bool(image.is_bigendian),
            image.header.frame_id,
        ),
        calibration=Calibration(
            tuple(cal.k), cal.distortion_model, tuple(cal.d), tuple(cal.r), tuple(cal.p)
        ),
        source_ns=_stamp(image),
        received_ns=received_ns,
        publication=None if publication == 2**64 - 1 else publication,
        pixels=bytes(image.data),
        depth_unit_m=0.001 if image.encoding == "16UC1" else None,
    )


def _subscribe(
    node: Any, source: str, device: RealSense, identity: Any, ready: dict[str, Packet]
) -> None:
    types = import_module("sensor_msgs.msg")
    qos = import_module("rclpy.qos").qos_profile_sensor_data
    topic = device.topic(source.split(".")[1])
    info_topic = topic.rsplit("/", 1)[0] + "/camera_info"
    images: dict[int, tuple[Any, str, int | None, int]] = {}
    calibrations: dict[int, Any] = {}
    publishers: dict[str, tuple[str, str]] = {}

    def receive(message: Any, info: dict[str, Any]) -> None:
        received_ns = monotonic_ns()
        stamp = _stamp(message)
        is_image = isinstance(message, types.Image)
        path = topic if is_image else info_topic
        identity_pair = _publisher(node, path, device.namespace, info)
        if publishers.setdefault(path, identity_pair) != identity_pair:
            raise ValueError(f"publisher changed on {path}")
        if is_image:
            images[stamp] = (
                message,
                identity_pair[0],
                info.get("publication_sequence_number"),
                received_ns,
            )
        else:
            calibrations[stamp] = message
        if stamp in images and stamp in calibrations:
            image, publisher, number, at = images.pop(stamp)
            ready[source] = _packet(
                identity, topic, image, calibrations.pop(stamp), publisher, number, at
            )
        for pending in (images, calibrations):
            if len(pending) > 3:
                pending.pop(next(iter(pending)))

    node.create_subscription(types.Image, topic, receive, qos)
    node.create_subscription(types.CameraInfo, info_topic, receive, qos)


def _identify(node: Any, executor: Any, device: RealSense, deadline: float) -> Any:
    service = import_module("realsense2_camera_msgs.srv").DeviceInfo
    path = f"{device.namespace}/device_info"
    client = node.create_client(service, path)
    try:
        if not client.wait_for_service(timeout_sec=max(0.0, deadline - monotonic())):
            raise TimeoutError(path)
        ns, _, name = device.namespace.rpartition("/")
        services = node.get_service_names_and_types_by_node(name, ns or "/")
        if node.count_services(path) != 1 or not any(s == path for s, _ in services):
            raise ValueError(f"ambiguous device service {path}")
        future = client.call_async(service.Request())
        executor.spin_until_future_complete(
            future, timeout_sec=max(0.0, deadline - monotonic())
        )
        if not future.done():
            raise TimeoutError(path)
        identity = future.result()
        if identity.serial_number != device.serial:
            raise ValueError(f"unexpected serial on {path}")
        return identity
    finally:
        node.destroy_client(client)


class Live:
    def __init__(self, cameras: Cameras, packets: Iterator[tuple[str, Packet]]):
        self.cameras = cameras
        self._packets = packets

    def poll(self) -> tuple[str, str]:
        try:
            source, row = next(self._packets)
        except Exception:
            for binding in self.cameras.bindings.values():
                self.cameras.disconnect(binding.role)
            raise
        return source, self.cameras.publish(source, row)


def _packets(
    executor: Any, sources: list[str], ready: dict[str, Packet], timeout_s: float
) -> Iterator[tuple[str, Packet]]:
    deadlines = dict.fromkeys(sources, monotonic() + timeout_s)
    while True:
        oldest = min(deadlines, key=deadlines.__getitem__)
        remaining = deadlines[oldest] - monotonic()
        if remaining <= 0:
            raise TimeoutError(f"no RGB-D data on {oldest}")
        executor.spin_once(timeout_sec=remaining)
        if ready:
            source, row = ready.popitem()
            deadlines[source] = monotonic() + timeout_s
            yield source, row


@contextmanager
def observe(
    cell: Cell,
    actor: str,
    devices: Mapping[str, RealSense],
    *,
    timing: Literal["receipt"],
    expected_layouts: Mapping[str, Layout] | None = None,
    timeout_s: float = 5.0,
    engine: str = "python",
    mode: str = "copy",
    capacity: int = 8,
) -> Generator[Live]:
    devices = dict(devices)
    authorize(cell, actor, devices)
    if timing != "receipt" or not isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("ROS requires receipt timing and a positive finite timeout")
    ros = import_module("rclpy")
    executor = import_module("rclpy.executors").SingleThreadedExecutor()
    node = ros.create_node("cosi_realsense_observer", use_global_arguments=False)
    executor.add_node(node)
    ready: dict[str, Packet] = {}
    cameras = None
    try:
        deadline = monotonic() + timeout_s
        identities = {
            r: _identify(node, executor, d, deadline) for r, d in devices.items()
        }
        sources = []
        for role, device in devices.items():
            for stream in device.streams:
                source = f"{role}.{stream}"
                sources.append(source)
                _subscribe(node, source, device, identities[role], ready)
        packets = _packets(executor, sources, ready, timeout_s)
        first: dict[str, Packet] = {}
        while len(first) < len(sources):
            name, row = next(packets)
            first.setdefault(name, row)
        cameras = bind(
            cell,
            actor,
            devices,
            first,
            timing=timing,
            expected_layouts=expected_layouts,
            capacity=capacity,
            engine=engine,
            mode=mode,
        )
        yield Live(cameras, packets)
    finally:
        if cameras:
            for role in devices:
                cameras.disconnect(role)
        executor.shutdown()
        node.destroy_node()
