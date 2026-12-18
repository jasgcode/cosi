# MuJoCo and Isaac joint observations

Use the same [UR7e reader](../ur7e/README.md) for named arm joints across simulators, or run lockstep position-servo control in MuJoCo through `cosi_sim.execution` and `cosi_sim.plant`. The optional `cosi-sim` package connects COSI to an existing simulation. The host owns the scene, physics stepping, resets and any motion.

Read-only observation capture supports joint positions only across MuJoCo, Isaac Sim and Isaac Lab. Lockstep control is implemented for MuJoCo radian position servos.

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

Use [Lockstep](cosi_sim/execution.py) and [Plant](cosi_sim/plant.py) to drive a MuJoCo arm one physics step at a time under the COSI [Supervisor](../../src/cosi/supervisor/session.py). `Lockstep` wraps the standard pack contract with preemption latency equal to one physics timestep and delegates stepping over a line-delimited JSON exchange. For an external MuJoCo interpreter, `worker(scene, python=..., keyframe="home")` launches `plant.py` in an isolated subprocess over a Unix socketpair.

At bind time, `Plant` checks that simulation time starts at zero with a whole-nanosecond timestep, maps each `prefix + joint` hinge joint to a single enabled radian position servo, and rejects joint spaces whose limits exceed the model’s joint or actuator bounds. Unbound actuators (such as a gripper) are left untouched.

- **Time and boundaries.** `handle()` processes `receive`, `cancel` and `retire` at the current simulation clock without stepping physics, rejecting fractional holds (`unaligned_hold`) and future start times (`too_early`). Only `tick()` advances `now_ns` by `timestep_ns`.
- **Release and retirement.** On the final tick of a hold or after preemption, `Plant` latches the measured `qpos` into `ctrl` (`release=True`) so the arm does not keep driving toward an expired target. During `retire`, `Lockstep` reports `draining` until the active hold preempts and returns `retired` before a successor can receive work.
- **Fail-closed sessions.** Any transport timeout, unexpected clock change or out-of-range control emits `controller_unknown` and seals the `Lockstep` session (`RuntimeError` on further calls) until a fresh session is bound.

```python
from types import SimpleNamespace

from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import Supervisor
from cosi_sim.execution import Lockstep
from cosi_sim.plant import Plant
from cosi_ur7e import UR7e

dt_ns = 2_000_000
hold_ns = 10 * dt_ns
space = JointSpace(
    "arm-v1", "position", "arm", UR7e().describe().joints, ((-2, 2),) * 6, 2 * hold_ns
)
limits = ExecutionLimits(2 * hold_ns, 4 * hold_ns)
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


pack = Lockstep("trial", 1, space, limits, Plant(data, step).handle, prefix="ur_")
cell = Cell(
    ResourceMap("trial", (Interface("position", "arm", "control"),), {}),
    {"arm": Owned("a", 1)},
)
supervisor = Supervisor(cell, space, limits, clock=lambda: pack.now_ns)
client = supervisor.client("a")
target = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6)
reply = client.submit(
    "move", JointTarget(space, target, hold_ns), expires_ns=2 * hold_ns
)
assert reply.command_id == 1
supervisor.observe(pack.handle(supervisor.dispatch(1).message))
reports = [report for _ in range(10) for report in pack.tick()]
for report in reports:
    supervisor.observe(report)
assert [(r["event"], r["at_ns"]) for r in reports] == [
    ("started", 0),
    ("completed", hold_ns),
]
assert client.status("move").execution == "completed"
assert pack.state["controls_rad"] == pack.state["positions_rad"]
```

Run `pixi run --locked just test tests/contracts/test_mujoco.py` for the 14 contract tests covering actuator mapping, cancellation, generation fencing and session sealing. With a MuJoCo Python environment, [check_mujoco_twin.py](../../tests/contracts/check_mujoco_twin.py) checks 102 commands, preemption and handoff against `mujoco.mj_step` within `1e-12`.
