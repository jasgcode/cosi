# MuJoCo and Isaac joint observations

Use the same [UR7e reader](../ur7e/README.md) for named arm joints across simulators. The optional `cosi-sim` package reads an existing simulation. The host owns the scene, physics stepping, resets and any motion. Only joint positions are supported here.

## Capture in the simulator

From the repository root, use the simulator’s Python 3.11+ interpreter to install `./packs/sim` or add `$PWD/packs/sim` to its `PYTHONPATH`. Import `cosi_sim` after starting the simulator. Choose one adapter. Sample at a completed physics step while the state is stable. Give each simulation run and reset a fresh `run` ID.

### MuJoCo

Use a loaded [MuJoCo](https://mujoco.readthedocs.io/en/stable/python.html) `MjData`. The adapter reads the model’s named hinge joints through their qpos addresses. Free bodies and sliders can change the offsets.

```py
import cosi_sim

row = cosi_sim.mujoco(data, run="trial-01")
```

### Isaac Sim

In a playing simulation, use an [Isaac Sim 6 experimental Articulation](https://docs.isaacsim.omniverse.nvidia.com/6.0.0/python_scripting/robots_simulation.html). Use the actual articulation path and simulation time in seconds for the current step. Create the handle once. The reader selects one batch row and uses rotational DOFs.

```py
import cosi_sim
from isaacsim.core.experimental.prims import Articulation

arm = Articulation("/World/UR7e")
row = cosi_sim.isaac_sim(arm, run="trial-01", environment=0, sim_time_s=sim_time_s)
```

### Isaac Lab

For an Isaac Lab articulation, use its joint names and measured `data.joint_pos` after updating the scene. Confirm the six required arm joints are rotational and measured in radians. Supply the experiment’s physics clock. Choose one environment per stream.

```py
import cosi_sim

row = cosi_sim.isaac_lab(arm, run="trial-01", environment=0, sim_time_s=sim_time_s)
```

## Read in COSI

For offline inspection, save one packet per line in the simulator process. Open a fresh file per stream and keep it open across samples.

```py
import json

with open("joints.jsonl", "x") as output:
    print(json.dumps(row, allow_nan=False), file=output)
```

In the COSI checkout, run `pixi install --locked` and enter `pixi shell`. Outside the checkout’s editable environment install `.` and `./packs/ur7e` together with Python 3.14. Set the expected topic to `/sim/<backend>/<environment>/joint_states` using `mujoco`, `isaac_sim` or `isaac_lab`. MuJoCo uses environment 0. This example expects a MuJoCo twin whose joint names start with `ur_`. Use `prefix=""` for unprefixed names.

```python
import json
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_ur7e import UR7e

resources = ResourceMap(
    "trial-01",
    (Interface("joint_states", "arm", "observe"),),
    {"arm": frozenset({"reader"})},
)
pack = UR7e(topic="/sim/mujoco/0/joint_states", prefix="ur_")
with open("joints.jsonl") as source:
    stream = pack.bind(Cell(resources, {}), "reader", map(json.loads, source))
    for sample in stream.samples:
        print(sample.source_ns, sample.positions_rad)
```

The topic is a logical stream name. One local producer supplies the packet. No ROS discovery takes place. Save the binding with the scene revision and run ID. The reader rejects a changed source, environment, clock or regressing time. It cannot detect a reset that reuses an ID without a timestamp regression.

`source_ns` is simulation time. `received_ns` is local monotonic time at capture. Keep these clocks separate. A GPU read can synchronize the host. JSONL is for inspection and replay, with no real-time guarantee.

Run `pixi run --locked just test tests/contracts/test_sim_packs.py` for SDK-free checks. MuJoCo and Isaac Lab with Newton were also exercised on a cart twin. The Isaac Sim path has been exercised with an articulation double and CUDA Warp arrays. An end-to-end Kit run remains open.
