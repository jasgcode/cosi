from collections import Counter
from importlib import import_module
from threading import Thread
from time import monotonic_ns
from typing import Any

from cosi.kernel.observations import Requirements
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_realsense import RealSense
from cosi_realsense.capture import observe

ros = import_module("rclpy")
types = import_module("sensor_msgs.msg")
DeviceInfo = import_module("realsense2_camera_msgs.srv").DeviceInfo
qos = import_module("rclpy.qos").qos_profile_sensor_data


def camera(role: str, device: RealSense) -> Any:
    node = ros.create_node(role, namespace="/cosi_test")

    def identify(request: Any, response: Any) -> Any:
        response.serial_number = device.serial
        response.firmware_version = "synthetic"
        return response

    node.create_service(DeviceInfo, f"{device.namespace}/device_info", identify)
    pubs = []
    for i, stream in enumerate(device.streams):
        topic = device.topic(stream)
        info = types.CameraInfo(width=640, height=480, distortion_model="plumb_bob")
        info.k = [400.0, 0.0, 320.0, 0.0, 400.0, 240.0, 0.0, 0.0, 1.0]
        info.d = [0.0] * 5
        info.header.frame_id = role + (
            "_depth_optical_frame" if stream == "depth" else "_color_optical_frame"
        )
        image = types.Image(
            width=640,
            height=480,
            encoding="rgb8" if i == 0 else "16UC1",
            step=640 * (3 if i == 0 else 2),
        )
        image.data = bytes([int(device.serial) * 10 + i]) * (image.step * image.height)
        images = node.create_publisher(types.Image, topic, qos)
        metadata = node.create_publisher(
            types.CameraInfo, topic.rsplit("/", 1)[0] + "/camera_info", qos
        )
        pubs.append((images, metadata, image, info))

    def tick() -> None:
        stamp = node.get_clock().now().to_msg()
        for i, (images, metadata, image, info) in enumerate(pubs):
            info.header.stamp = stamp
            image.header = info.header
            if i == 0:
                images.publish(image)
            metadata.publish(info)
            if i != 0:
                images.publish(image)

    node.create_timer(1 / 30, tick)
    return node


def trial(devices: dict[str, RealSense]) -> None:
    interfaces = tuple(
        Interface(f"{role}.{stream}", role, "observe")
        for role, d in devices.items()
        for stream in d.streams
    )
    cell = Cell(
        ResourceMap(
            "synthetic", interfaces, {r: frozenset({"reader"}) for r in devices}
        ),
        {},
    )
    req = Requirements(tuple(i.name for i in interfaces), 500_000_000, 150_000_000)
    expected = [int(d.serial) * 10 + i for d in devices.values() for i in range(3)]
    for engine in ("python", "rust"):
        for mode in ("copy", "borrow"):
            with observe(
                cell, "reader", devices, timing="receipt", engine=engine, mode=mode
            ) as live:
                updates: Counter[str] = Counter()
                for minimum in (0, 30):
                    while any(updates[s] < minimum for s in req.sources):
                        name, status = live.poll()
                        assert status == "accepted", status
                        updates[name] += 1
                    images = live.cameras.select("reader", req, monotonic_ns())
                    assert not isinstance(images, str), images
                    assert [i.pixels[0] for i in images] == expected
                    for image in images:
                        assert (
                            image.stamp.captured_ns is None
                            and image.stamp.timing == "receipt"
                        )
                        assert image.stamp.sequence == updates[image.source] + 1
                        image.pixels.release()
                print(len(devices), "devices", engine, mode, dict(updates))
            assert live.cameras.select("reader", req, monotonic_ns()) == "disconnected"
    wrong = devices | {"wrist": RealSense("wrong", "/cosi_test/wrist")}
    try:
        with observe(cell, "reader", wrong, timing="receipt"):
            raise AssertionError("accepted wrong device")
    except ValueError as error:
        assert "serial" in str(error)
        print("wrong serial rejected")


def main() -> None:
    with ros.init(args=[]):
        executor = import_module("rclpy.executors").SingleThreadedExecutor()
        devices = {
            r: RealSense(str(i), f"/cosi_test/{r}", ("rgb", "depth", "depth_aligned"))
            for i, r in enumerate(("wrist", "overhead", "side"), 1)
        }
        nodes = [camera(r, d) for r, d in devices.items()]
        for n in nodes:
            executor.add_node(n)
        thread = Thread(target=executor.spin, daemon=True)
        thread.start()
        try:
            trial({k: d for k, d in devices.items() if k != "side"})
            trial(devices)
        finally:
            executor.shutdown()
            thread.join(2)
            for n in nodes:
                n.destroy_node()


if __name__ == "__main__":
    main()
