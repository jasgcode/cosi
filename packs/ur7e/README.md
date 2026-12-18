# UR7e joint observations

The experimental `cosi-ur7e` package reads six joint positions in radians. It uses COSI reader permissions and exposes no motion interface. It works with recorded data without loading ROS or MoveIt.

Use the [optional RViz view](../rviz/README.md) to inspect the arm beside wrist and overhead RGB feeds.

Use the [MuJoCo and Isaac adapters](../sim/README.md) to read the same six joints from a simulated arm.

## Try a recorded sample

From the repository root enter the [Pixi environment](../../README.md#check-the-handoff) with `pixi shell`. Alternatively, install both local packages in a Python 3.14 environment with `python -m pip install . ./packs/ur7e`.

```python
from dataclasses import asdict

from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_ur7e import UR7e

resources = ResourceMap(
    "study-1",
    (Interface("joint_states", "arm", "observe"),),
    {"arm": frozenset({"C"})},
)
cell = Cell(resources, {})
pack = UR7e()
row = {
    "topic": "/joint_states",
    "publishers": 1,
    "source_id": "fixture-1",
    "clock_id": "scripted",
    "source_ns": 0,
    "received_ns": 500,
    "names": list(reversed(pack.describe().joints)),
    "positions": [0.6, 0.5, 0.4, 0.3, 0.2, 0.1],
}
stream = pack.bind(cell, "C", [row], require={"joint_positions"})
print(asdict(stream.binding))
(sample,) = stream.samples
assert sample.positions_rad == (0.1, 0.2, 0.3, 0.4, 0.5, 0.6)
```

The caller supplies a trusted cell and deployment. Bind checks the reader and required capabilities before consuming the source. It validates the first message immediately. Subsequent samples are checked during iteration. Save the binding and source kind with the study. Core experiment manifests do not yet record external pack sessions.

## Capture from a ROS test source

With a single test publisher already running, use a shell with ROS sourced and its own Python interpreter. From the repository root, capture ten messages to a fresh file.

```bash
capture=$(mktemp) || exit 1
python3 packs/ur7e/cosi_ur7e/capture.py --topic /joint_states --count 10 --timeout 5 > "$capture"
```

Check the exit status before using the file. The timeout applies to each wait for a message. Treat a nonzero exit as an incomplete capture. The helper subscribes independently of COSI. Keep raw recordings within the lab’s access boundary. The application’s reader check applies when binding the data.

Back in the Python session above, supply the path printed by `echo "$capture"` in the ROS shell.

```python
import json
from pathlib import Path

path = Path(input("Capture path: "))
with path.open() as source:
    stream = pack.bind(cell, "C", map(json.loads, source))
    for sample in stream.samples:
        print(sample.received_ns, sample.positions_rad, sample.publication_gap)
```

Set `UR7e(topic="/cell/joint_states", prefix="arm_")` for a namespaced topic with prefixed joints. The prefix applies to joint names only. Preserve the ROS header time and local monotonic callback time separately. The publisher ID tracks continuity within the capture. It cannot authenticate a physical arm or establish clock synchronization.

## Check the Lyrical mock

Use an isolated ROS 2 Lyrical environment with `ur_robot_driver` and `ros2controlcli`. Start the [official driver](https://docs.universal-robots.com/Universal_Robots_ROS_Documentation/lyrical/doc/ur_robot_driver/ur_robot_driver/doc/usage/startup.html) with mock hardware and the trajectory controller inactive.

```bash
ros2 launch ur_robot_driver ur_control.launch.py ur_type:=ur7e \
  robot_ip:=127.0.0.1 use_mock_hardware:=true \
  activate_joint_controller:=false launch_rviz:=false
```

In a second shell in the same environment, check `ros2 control list_hardware_components` for `mock_components/GenericSystem`. Use `ros2 topic info /joint_states --verbose` to confirm a single publisher named `joint_state_broadcaster`. Stop if either check fails.

[Capture and replay](#capture-from-a-ros-test-source) with `--count 1000`. Compare the six decoded values by joint name against `$(ros2 pkg prefix --share ur_description)/config/initial_positions.yaml`. To test a prefix, restart with `tf_prefix:=lab_` and replay with `UR7e(prefix="lab_")`. Start a fresh binding after every restart.

## Reading continuity

Capture counts delivered messages. The pack checks each row as you consume the stream. A sample carries the optional ROS `publication_sequence_number` and `reception_sequence_number`. Only the [publisher counter](https://github.com/ros2/rmw/blob/lyrical/rmw/include/rmw/types.h#L607-L628) determines `publication_gap`.

| Consecutive publication numbers | Gap | Interpretation |
| --- | --- | --- |
| 10, 11 | `0` | The two publications were consecutive. |
| 10, 15 | `4` | Four intervening publications are absent from this recording. |
| Either row lacks a publication number | `None` | Continuity is unknown. |

The first sample has no previous row, so its gap is `None`. Older recordings without counters still work. A gap preserves the next valid sample and identifies missing evidence. It cannot tell you where the loss happened.

If a known publication number repeats or decreases, including at rollover, iteration ends with `ValueError`. The same applies if source or receipt time moves backwards. Equal timestamps are allowed. Preserve the raw recording and start a new binding for a new clock epoch.

## Compatibility and limits

The order follows the [arm_primitives UR7e configuration](https://github.com/jasgcode/arm_primitives/blob/30b61e2afd497c3017266611c8403b3abd5e3848/arm_primitives/config/arms/ur7e.yaml). Take all six values from one [JointState](https://github.com/ros2/common_interfaces/blob/lyrical/sensor_msgs/msg/JointState.msg). A partial update cannot fill a joint from a previous message. The decoder ignores extra gripper joints. Capture writes nonfinite positions as JSON `null` to preserve joint alignment. A missing or nonfinite value for any required arm joint still fails validation.

On ROS 2 Lyrical with UR driver 6.3.1 and Fast DDS, the pack replayed 1,000 mock samples each with default names, prefixed names and six distinct starting positions. The distinct pose checked joint ordering because the default shoulder pan and elbow values are both zero. A separate 30-second startup capture received publication numbers 1 through 15,000 without a gap. This validates read-only mock observations. Physical hardware, motion and real-time guarantees remain unverified.

Run `pixi run --locked just test tests/contracts/test_ur7e.py` for offline coverage. See the [pack design](../../docs/reference/pack-design.md) for the proposed integration boundary.
