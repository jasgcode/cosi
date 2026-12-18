# RealSense observations

Use one `RealSense` per camera. A role such as `wrist` identifies the view a study needs. The deployment supplies a serial number and the full ROS node path, including the camera name. The pack reads images and calibration. It does not launch drivers or control hardware.

The [optional RViz view](../rviz/README.md) displays wrist and overhead RGB topics directly alongside a UR7e.

## Select two views offline

Run from `pixi shell` in the repository. For a separate Python 3.14 environment, install both packages with `python -m pip install . ./packs/realsense`. This example uses synthetic one-pixel images and a shared monotonic clock.

```python
from cosi.execution.camera import Layout
from cosi.kernel.observations import Requirements
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_realsense import Calibration, Packet, RealSense, bind

devices = {
    "wrist": RealSense("A", "/lab/wrist", ("rgb",)),
    "overhead": RealSense("B", "/lab/overhead", ("rgb",)),
}
resources = ResourceMap(
    "study-1",
    tuple(Interface(f"{role}.rgb", role, "observe") for role in devices),
    {role: frozenset({"policy"}) for role in devices},
)
cell = Cell(resources, {})
request = Requirements(("wrist.rgb", "overhead.rgb"), 100_000_000, 20_000_000)
first = {
    f"{role}.rgb": Packet(
        serial=device.serial,
        topic=device.topic("rgb"),
        publisher=f"test-{role}",
        layout=Layout(1, 1, "rgb8", 3, optical_frame=f"{role}_color_optical_frame"),
        calibration=Calibration((1, 0, 0, 0, 1, 0, 0, 0, 1), "plumb_bob", (0,) * 5),
        pixels=bytes([index, 0, 0]),
        clock_id="scripted",
        source_ns=100 + index,
        captured_ns=100 + index,
        received_ns=110 + index,
    )
    for index, (role, device) in enumerate(devices.items(), 1)
}
cameras = bind(cell, "policy", devices, first)
images = cameras.select("policy", request, now_ns=120)
assert not isinstance(images, str), images
try:
    assert [image.pixels[0] for image in images] == [1, 2]
finally:
    for image in images:
        image.pixels.release()
```

The first packet for each source is already buffered. Call `cameras.publish(source, packet)` for subsequent frames. Keep the returned status, including `full` when no slot is free. A selection returns images in requested order or a reason such as `missing`, `stale`, `skew` or `refused`. Release every view after its last use. See [buffer ownership](../../docs/reference/observation-streaming.md#hold-a-frame-during-inference).

## Connect ROS cameras

Use ROS 2 Lyrical with the [RealSense wrapper](https://github.com/realsenseai/realsense-ros). Run a separate driver node for each serial. For example, `camera_namespace:=lab camera_name:=wrist` gives the node path `/lab/wrist`. Replace A and B above with the serials reported by the nodes’ `device_info` services. Use the same devices, cell and request from the example. Run this part only in a sourced ROS environment with both packages installed.

```py
from time import monotonic_ns

import rclpy
from cosi_realsense.capture import observe

with rclpy.init(args=[]):
    with observe(cell, "policy", devices, timing="receipt") as live:
        source, status = live.poll()
        print(source, status)
        images = live.cameras.select("policy", request, monotonic_ns())
        if isinstance(images, str):
            print(images)
        else:
            for image in images:
                print(image.source, image.stamp)
                image.pixels.release()
```

Each poll waits for one image paired with its own `CameraInfo` by ROS header time. Keep polling to drive capture. There is no background collector. The default timeout is five seconds for discovery and five seconds per stream for matched data. A transport failure ends the live session. Reopen to bind new publishers. Use independent sessions if cameras must survive one another’s transport failures.

| Stream | ROS topic suffix | Expected data |
| --- | --- | --- |
| `rgb` | `color/image_raw` | RGB8 |
| `depth` | `depth/image_rect_raw` | 16UC1 depth |
| `depth_aligned` | `aligned_depth_to_color/image_raw` | 16UC1 in the RGB geometry |

The default streams are `("rgb", "depth")`. Declare an observation interface for each requested stream and grant read access to its role. For aligned depth, enable alignment in the driver and include RGB. The ROS adapter uses the [wrapper’s millimetre depth scale](https://github.com/realsenseai/realsense-ros/blob/ros2-master/realsense2_camera/include/constants.h). Use `expected_layouts` to require specific layouts at startup. Subsequent profile, calibration or publisher changes invalidate the binding.

## Interpret timing and evidence

The live adapter requires explicit `timing="receipt"`. Age and skew then measure local image callback times. Exposure time and cross-camera synchronization remain unknown. Offline `bind` defaults to capture timing and requires the producer to supply verified `captured_ns` values in one monotonic domain. Selection checks the newest available frames and can refuse an out-of-skew set.

Save `cameras.bindings` and each image’s `stamp` with the trial. The publication gap refers to adjacent input messages with known counters. The local sequence counts validated packets, including packets dropped under buffer pressure. These counters are independent per stream. The pack does not record pixels or attach a hardware session to an experiment manifest.

## Verify the pack

Run `pixi run --locked just test tests/realtime/test_realsense.py` for the 24 offline scenarios. Six run across both buffer engines and both read modes.

For the optional synthetic ROS trial, use an isolated Lyrical graph with `realsense2_camera_msgs`, Python 3.14 and the repository packages. Run from the repository root.

```bash
cargo build --locked -p cosi-camera
COSI_CAMERA_BUILD=debug PYTHONPATH="$PWD/src:$PWD/packs/realsense:$PYTHONPATH" python3 tests/realtime/check_realsense_ros.py
```

This exercises two and three simulated cameras across Python and Rust with copy and borrow. It uses generated images, synthetic device services and the official ROS message types. Physical cameras, USB bandwidth, camera placement and exposure timing remain unverified.
