# MuJoCo execution and simulator observations

Use the same [UR7e reader](../ur7e/README.md) for named joint positions in MuJoCo, Isaac Sim and Isaac Lab. For read-only capture, the simulator host owns stepping and resets. For [lockstep execution](#lockstep-execution-in-mujoco), a dedicated MuJoCo worker owns a fresh world. Only that worker writes to its actuators and steps physics.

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

Run `pixi run --locked just test tests/contracts/test_sim_packs.py` for SDK-free observation checks. MuJoCo and Isaac Lab with Newton were also exercised on a cart twin. The Isaac Sim path has been exercised with an articulation double and CUDA Warp arrays. An end-to-end Kit run remains open.

## Lockstep execution in MuJoCo

Run the host code below in Python 3.14. From the repository root, install the core and both optional packages with `python -m pip install . ./packs/sim ./packs/ur7e`. On Linux x86-64 the project’s Pixi environment already exposes them. For a real scene, point the worker at an interpreter that has MuJoCo installed. It can differ from the host interpreter.

In lockstep mode, the world waits while your policy thinks. The [supervisor](../../src/cosi/supervisor/session.py) decides whether a command may run. [Lockstep](cosi_sim/execution.py) schedules an authorized command. The [worker](cosi_sim/plant.py) applies it one physics step at a time and returns the measured angles and velocities.

At bind time, `Plant` checks that simulation time starts at zero with a whole-nanosecond timestep, maps each `prefix + joint` hinge joint to a single enabled radian position servo, and rejects joint spaces whose limits exceed the model’s joint or actuator bounds. Unbound actuators (such as a gripper) are left untouched.

- **Time.** `handle()` processes `receive`, `cancel` and `retire` without stepping physics. Fractional holds return `unaligned_hold` and future starts return `too_early`. Each acknowledged active `tick()` advances the clock by one timestep. Idle ticks leave the world paused.
- **Release.** Pending cancellation takes zero steps. Active cancellation requests release after one more step. On release the worker copies the measured angles into the servo targets once. A completed hold proves elapsed input duration. Check velocity and tracking error separately to determine whether the arm settled or reached the target.
- **Handoff.** If retirement returns `draining`, finish the active tick, forward its reports, then send the same retirement request again. A successor stays blocked until the supervisor observes the matching `retired` report.
- **Lost evidence.** An ambiguous step returns `controller_unknown` and blocks further calls. Close the worker and start a new session with a fresh ID. Never replay the uncertain step. A target rejected before execution leaves the simulation unchanged.

If you have the UR7e scene, [compare against direct MuJoCo](#run-the-ur7e-twin-comparison). Otherwise, [try one hold](#apply-one-target-for-20-ms) with the example stand-in below.

### Run the UR7e twin comparison

The checkout does not include the twin assets. Set `TWIN_SCENE` to the local scene XML and `TWIN_PY` to the Python interpreter with MuJoCo installed. The [comparison](../../tests/contracts/check_mujoco_twin.py) expects the cart twin's `home` keyframe at time zero, a 2 ms timestep, `ur_` joint names, and the six named UR arm servos. The example uses a ±2 radian command range. Keep the scene and its assets together. No ROS connection, renderer or physical arm is required.

```bash
python tests/contracts/check_mujoco_twin.py "$TWIN_SCENE" "$TWIN_PY"
```

The harness runs 100 full 20 ms commands, cancels one and retires one during a handoff. It compares each of 1,008 physics steps against a separate direct MuJoCo run. Each maximum absolute error must be below `1e-12` for joint positions, velocities and post-step controls. This checks the adapter against the same model. It cannot establish physical fidelity or wall-clock deadlines.

### Apply one target for 20 ms

Define this function in the host Python session. It requests a 0.05 radian change to the first joint. Keep the pack and worker in the trusted experiment loop. Give each policy its own supervisor client.

```python
from uuid import uuid4

from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import Supervisor
from cosi_sim.execution import Lockstep
from cosi_ur7e import UR7e

hold_ns = 20_000_000
space = JointSpace(
    "arm-v1", "position", "arm", UR7e().describe().joints, ((-2, 2),) * 6, 2 * hold_ns
)


def run_hold(exchange):
    session = uuid4().hex
    limits = ExecutionLimits(2 * hold_ns, 4 * hold_ns)
    pack = Lockstep(session, 1, space, limits, exchange, prefix="ur_")
    cell = Cell(
        ResourceMap(session, (Interface("position", "arm", "control"),), {}),
        {"arm": Owned("a", 1)},
    )
    supervisor = Supervisor(cell, space, limits, clock=lambda: pack.now_ns)
    client = supervisor.client("a")
    target = pack.state["positions_rad"].copy()
    target[0] += 0.05
    action = JointTarget(space, tuple(target), hold_ns)
    reply = client.submit("move", action, expires_ns=2 * hold_ns)
    if reply.command_id is None:
        raise RuntimeError(reply.outcome)
    dispatch = supervisor.dispatch(reply.command_id)
    if dispatch.message is None:
        raise RuntimeError(dispatch.outcome)
    receipt = supervisor.observe(pack.handle(dispatch.message))
    if receipt != "received":
        raise RuntimeError(receipt)
    for _ in range(hold_ns // pack.timestep_ns):
        for report in pack.tick():
            supervisor.observe(report)
            if report["event"] == "controller_unknown":
                raise RuntimeError("Close the worker and start a new session")
    print(client.status("move").execution, pack.now_ns)
    print("Requested", target[0], "measured", pack.state["positions_rad"][0])
    return pack
```

**With the twin**, export `TWIN_SCENE` and `TWIN_PY` before starting Python. Run the function with a fresh worker.

```python
import os
from pathlib import Path

from cosi_sim.execution import worker

with worker(Path(os.environ["TWIN_SCENE"]), python=Path(os.environ["TWIN_PY"])) as send:
    pack = run_hold(send)
```

**Without MuJoCo**, run the following replacement for the worker block. It uses a small Python model to demonstrate the protocol. Its motion is synthetic.

<details>
<summary>Run the example with a stand-in for the six servos</summary>

```python
from types import SimpleNamespace

from cosi_sim.plant import Plant

model = SimpleNamespace(
    opt=SimpleNamespace(timestep=0.002, disableflags=0, disableactuator=0),
    njnt=6,
    nu=6,
    joint=lambda i: SimpleNamespace(name="ur_" + space.joints[i]),
    jnt_type=[3] * 6,
    jnt_qposadr=list(range(6)),
    jnt_dofadr=list(range(6)),
    jnt_limited=[1] * 6,
    jnt_range=[[-3, 3]] * 6,
    actuator_trntype=[0] * 6,
    actuator_trnid=[[i, -1] for i in range(6)],
    actuator_gear=[[1, 0, 0, 0, 0, 0]] * 6,
    actuator_group=[0] * 6,
    actuator_dyntype=[0] * 6,
    actuator_gaintype=[0] * 6,
    actuator_biastype=[1] * 6,
    actuator_gainprm=[[100]] * 6,
    actuator_biasprm=[[0, -100, -10]] * 6,
    actuator_ctrllimited=[1] * 6,
    actuator_ctrlrange=[[-2, 2]] * 6,
)
data = SimpleNamespace(
    model=model, time=0.0, ctrl=[0.0] * 6, qpos=[0.0] * 6, qvel=[0.0] * 6
)


def step(m, d):
    d.time += m.opt.timestep
    for i in range(6):
        d.qvel[i] = d.ctrl[i] - d.qpos[i]
        d.qpos[i] += 0.1 * d.qvel[i]


pack = run_hold(Plant(data, step).handle)
assert pack.state["controls_rad"] == pack.state["positions_rad"]
```

</details>

Both paths should print `completed 20000000`. The second line shows why completion and tracking need separate checks. The worker held the input for 20 ms, but the measured angle can still differ from the requested angle.

Run `pixi run --locked just test tests/contracts/test_mujoco.py` for the 20 contract cases covering binding, execution windows, duplicate and stale commands, cancellation, ownership transfer, missing acknowledgements and resets.
