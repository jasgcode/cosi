import json
import math
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from uuid import uuid4


def reference(scene: Path) -> None:
    mj = import_module("mujoco")
    model = mj.MjModel.from_xml_path(str(scene))
    data = mj.MjData(model)
    mj.mj_resetDataKeyframe(model, data, model.key("home").id)
    names = ("shoulder_pan", "shoulder_lift", "elbow", "wrist_1", "wrist_2", "wrist_3")
    actuators = [model.actuator("ur_" + name).id for name in names]
    joints = model.actuator_trnid[actuators, 0]
    q = model.jnt_qposadr[joints]
    v = model.jnt_dofadr[joints]
    errors = [0.0, 0.0, 0.0]
    trace = json.load(sys.stdin)
    for tick, (target, positions, velocities, controls) in enumerate(trace, 1):
        data.ctrl[actuators] = target
        mj.mj_step(model, data)
        if tick % 10 == 0 or tick in (1004, 1008):
            data.ctrl[actuators] = data.qpos[q]
        actual = (data.qpos[q], data.qvel[v], data.ctrl[actuators])
        expected = (positions, velocities, controls)
        for i, (values, recorded) in enumerate(zip(actual, expected, strict=True)):
            error = float(abs(values - recorded).max())
            assert error < 1e-12, (tick, i, error)
            errors[i] = max(errors[i], error)
    print(
        f"MuJoCo {mj.__version__}, {len(trace)} ticks, max errors (rad, rad/s, rad) {errors}"
    )


def compare(scene: Path, python: Path) -> None:
    from cosi.kernel.actions import JointSpace, JointTarget
    from cosi.kernel.authorization import ExecutionLimits
    from cosi.kernel.resources import Cell, Interface, ResourceMap
    from cosi.kernel.step import Owned
    from cosi.supervisor.session import Supervisor
    from cosi_sim.execution import Lockstep, worker
    from cosi_ur7e import UR7e

    session = uuid4().hex
    hold = 20_000_000
    space = JointSpace(
        "arm-v1", "position", "arm", UR7e().describe().joints, ((-2, 2),) * 6, 2 * hold
    )
    limits = ExecutionLimits(2 * hold, 4 * hold)
    cell = Cell(
        ResourceMap(session, (Interface("position", "arm", "control"),), {}),
        {"arm": Owned("a", 1)},
    )
    trace = []
    with worker(scene, python=python) as exchange:
        pack = Lockstep(session, 1, space, limits, exchange, prefix="ur_")
        assert pack.timestep_ns == 2_000_000
        supervisor = Supervisor(cell, space, limits, clock=lambda: pack.now_ns)
        client = supervisor.client("a")
        home = pack.state["positions_rad"]
        for i in range(102):
            target = tuple(
                x + 0.05 * (math.cos(i * 0.12 + j) if i else float(j == 0))
                for j, x in enumerate(home)
            )
            request = client.submit(
                str(i), JointTarget(space, target, hold), expires_ns=pack.now_ns + hold
            )
            assert request.command_id is not None, request
            message = supervisor.dispatch(request.command_id).message
            assert message
            receipt = supervisor.observe(pack.handle(message))
            assert receipt == "received"
            for k in range(10 if i < 100 else 4):
                if i == 100 and k == 3:
                    cancel = dict(
                        op="cancel",
                        session=session,
                        resource="arm",
                        generation=1,
                        id=request.command_id,
                    )
                    outcome = supervisor.observe(pack.handle(cancel))
                    assert outcome == "cancelling"
                if i == 101 and k == 3:
                    supervisor.revoke("a", successor="b")
                    outcome = supervisor.observe(
                        pack.handle(supervisor.retirement_request())
                    )
                    assert outcome == "draining"
                    early = supervisor.client("b").request_control("early")
                    assert early.outcome != "granted"
                for report in pack.tick():
                    outcome = supervisor.observe(report)
                    assert outcome in ("started", "completed", "preempted"), report
                state = pack.state
                trace.append(
                    [
                        target,
                        state["positions_rad"],
                        state["velocities_rad_s"],
                        state["controls_rad"],
                    ]
                )
            assert client.status(str(i)).execution == (
                "completed" if i < 100 else "preempted"
            )
        supervisor.observe(pack.handle(supervisor.retirement_request()))
        grant = supervisor.client("b").request_control("late")
        assert grant.outcome == "granted"
    subprocess.run(
        [python, "-I", __file__, scene, "--reference"],
        input=json.dumps(trace),
        text=True,
        check=True,
    )


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit(
            "Run without -O and pass scene.xml and the MuJoCo Python executable"
        )
    if sys.argv[2] == "--reference":
        reference(Path(sys.argv[1]))
    else:
        compare(Path(sys.argv[1]), Path(sys.argv[2]))
