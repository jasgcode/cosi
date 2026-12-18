from types import SimpleNamespace
from typing import Any

import pytest

from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor.session import Supervisor
from cosi_sim.execution import Lockstep
from cosi_sim.plant import Plant
from cosi_ur7e import UR7e

DT = 2_000_000
HOLD = 10 * DT
SPACE = JointSpace(
    "arm-v1", "position", "arm", UR7e().describe().joints, ((-2, 2),) * 6, 2 * HOLD
)
LIMITS = ExecutionLimits(2 * HOLD, 4 * HOLD)
TARGET = [0.11, 0.22, 0.33, 0.44, 0.55, 0.66]


def scene() -> SimpleNamespace:
    model = SimpleNamespace(
        opt=SimpleNamespace(timestep=0.002, disableflags=0, disableactuator=0),
        njnt=6,
        nu=7,
        joint=lambda i: SimpleNamespace(name="ur_" + SPACE.joints[i]),
        jnt_type=[3] * 6,
        jnt_qposadr=list(range(1, 7)),
        jnt_dofadr=list(range(6)),
        jnt_limited=[1] * 6,
        jnt_range=[[-3, 3]] * 6,
        actuator_trntype=[0] * 6 + [3],
        actuator_trnid=[[i, -1] for i in range(6)] + [[0, -1]],
        actuator_gear=[[1, 0, 0, 0, 0, 0]] * 7,
        actuator_group=[0] * 7,
        actuator_dyntype=[0] * 7,
        actuator_gaintype=[0] * 7,
        actuator_biastype=[1] * 7,
        actuator_gainprm=[[100]] * 7,
        actuator_biasprm=[[0, -100, -10]] * 7,
        actuator_ctrllimited=[1] * 7,
        actuator_ctrlrange=[[-2, 2]] * 7,
    )
    return SimpleNamespace(
        model=model,
        time=0.0,
        ctrl=[0.0] * 6 + [87.0],
        qpos=[9.0] + [0.0] * 6,
        qvel=[0.0] * 6,
        inputs=[],
    )


def step(model: Any, data: Any) -> None:
    data.inputs.append(data.ctrl.copy())
    data.time += model.opt.timestep
    for i in range(6):
        data.qvel[i] = data.ctrl[i] - data.qpos[i + 1]
        data.qpos[i + 1] += 0.1 * data.qvel[i]


def bind(data: Any, *, session: str = "trial", lose_ack: bool = False) -> Lockstep:
    plant = Plant(data, step)

    def exchange(message: dict) -> dict:
        result = plant.handle(message)
        if lose_ack and data.inputs:
            raise TimeoutError
        return result

    return Lockstep(session, 1, SPACE, LIMITS, exchange, prefix="ur_")


def command(**changes: Any) -> dict:
    raw = dict(
        session="trial",
        resource="arm",
        owner="a",
        generation=1,
        id=1,
        space=SPACE.id,
        positions_rad=TARGET,
        issued_ns=0,
        not_before_ns=0,
        expires_ns=2 * HOLD,
        hold_ns=HOLD,
    )
    return dict(op="receive", command=raw | changes)


CANCEL = dict(op="cancel", session="trial", resource="arm", generation=1, id=1)


def test_bind_at_home() -> None:
    data = scene()
    pack = bind(data)
    assert pack.now_ns == 0 and pack.timestep_ns == DT
    assert pack.state["positions_rad"] == [0.0] * 6
    assert not data.inputs


def test_missing_joint() -> None:
    data = scene()
    data.model.njnt -= 1
    with pytest.raises(ValueError, match="joint"):
        bind(data)


def test_ambiguous_transmission() -> None:
    data = scene()
    data.model.actuator_trnid[1] = [0, -1]
    with pytest.raises(ValueError, match="transmission"):
        bind(data)


def test_wrong_control_mode() -> None:
    data = scene()
    data.model.actuator_biastype[1] = 0
    with pytest.raises(ValueError, match="servo"):
        bind(data)


def test_actuator_order() -> None:
    data = scene()
    data.model.actuator_trnid[:6] = reversed(data.model.actuator_trnid[:6])
    pack = bind(data)
    pack.handle(command())
    pack.tick()
    assert data.inputs[0][:6] == TARGET[::-1]


def test_gripper_untouched() -> None:
    data = scene()
    pack = bind(data)
    pack.handle(command())
    for _ in range(10):
        pack.tick()
    assert len(data.inputs) == 10 and all(row[6] == 87 for row in data.inputs)
    assert data.ctrl[6] == 87


def test_ten_steps_through_supervisor() -> None:
    data = scene()
    pack = bind(data)
    cell = Cell(
        ResourceMap("trial", (Interface("position", "arm", "control"),), {}),
        {"arm": Owned("a", 1)},
    )
    supervisor = Supervisor(cell, SPACE, LIMITS, clock=lambda: pack.now_ns)
    client = supervisor.client("a")
    request = client.submit(
        "move", JointTarget(SPACE, tuple(TARGET), HOLD), expires_ns=2 * HOLD
    )
    assert request.command_id == 1
    message = supervisor.dispatch(1).message
    assert message
    supervisor.observe(pack.handle(message))
    message["command"]["positions_rad"][0] = 1.9
    reports = [report for _ in range(10) for report in pack.tick()]
    for report in reports:
        supervisor.observe(report)
    assert [(r["event"], r["at_ns"]) for r in reports] == [
        ("started", 0),
        ("completed", HOLD),
    ]
    assert client.status("move").execution == "completed"
    assert pack.now_ns == HOLD and [v[:6] for v in data.inputs] == [TARGET] * 10
    assert reports[-1]["applied_rad"] == TARGET
    assert reports[-1]["positions_rad"] == data.qpos[1:] != TARGET
    assert reports[-1]["velocities_rad_s"] == data.qvel


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"hold_ns": 5_000_000}, "unaligned_hold"),
        ({"positions_rad": [2.01] * 6}, "invalid_target"),
        ({"positions_rad": [float("nan")] * 6}, "invalid_target"),
        ({"expires_ns": HOLD - 1}, "insufficient_time"),
        ({"generation": 0}, "stale_generation"),
    ],
    ids=["fractional", "limit", "nonfinite", "short_window", "stale"],
)
def test_rejected_without_motion(changes: dict, error: str) -> None:
    data = scene()
    pack = bind(data)
    assert pack.handle(command(**changes))["event"] == error
    assert not pack.tick()
    assert not data.inputs and data.ctrl[:6] == [0] * 6


def test_exact_expiry() -> None:
    pack = bind(scene())
    assert pack.handle(command(expires_ns=HOLD))["event"] == "received"
    for _ in range(9):
        pack.tick()
    assert pack.tick()[-1]["event"] == "completed"


def test_duplicate() -> None:
    data = scene()
    pack = bind(data)
    pack.handle(command())
    pack.tick()
    assert pack.handle(command())["event"] == "duplicate"
    for _ in range(12):
        pack.tick()
    assert len(data.inputs) == 10


def test_cancel_pending() -> None:
    data = scene()
    pack = bind(data)
    pack.handle(command())
    assert pack.handle(CANCEL)["event"] == "cancelled_before_start"
    assert not pack.tick() and not data.inputs


def test_cancel_running() -> None:
    data = scene()
    pack = bind(data)
    pack.handle(command())
    pack.tick()
    assert pack.handle(CANCEL)["event"] == "cancelling"
    assert pack.tick()[-1]["event"] == "preempted"
    assert len(data.inputs) == 2 and data.ctrl[:6] == data.qpos[1:] != TARGET


def test_expiry_latches_measured_pose() -> None:
    data = scene()
    pack = bind(data)
    pack.handle(command(hold_ns=DT))
    assert pack.tick()[-1]["event"] == "completed"
    assert data.ctrl[:6] == data.qpos[1:] != TARGET
    assert pack.state["controls_rad"] == data.qpos[1:]


def test_transfer_blocks_successor_until_release() -> None:
    data = scene()
    pack = bind(data)
    pack.handle(command())
    pack.tick()
    retire = dict(op="retire", session="trial", resource="arm", generation=2)
    assert pack.handle(retire)["event"] == "draining"
    successor = command(id=2, generation=2, owner="b")
    assert pack.handle(successor)["event"] == "draining"
    assert pack.tick()[-1]["event"] == "preempted"
    assert data.ctrl[:6] == data.qpos[1:]
    assert pack.handle(retire)["event"] == "retired"
    assert pack.handle(command(id=3))["event"] == "stale_generation"
    assert pack.handle(successor)["event"] == "received"


def test_missing_ack_seals_session() -> None:
    data = scene()
    pack = bind(data, lose_ack=True)
    pack.handle(command(hold_ns=DT))
    assert [r["event"] for r in pack.tick()] == ["controller_unknown"]
    with pytest.raises(RuntimeError):
        pack.tick()
    with pytest.raises(RuntimeError):
        pack.handle(dict(op="retire", session="trial", resource="arm", generation=2))
    assert len(data.inputs) == 1 and pack.now_ns == 0


def test_reset_needs_fresh_session() -> None:
    data = scene()
    pack = bind(data)
    pack.handle(command())
    pack.tick()
    data.time = 0
    assert pack.tick()[-1]["event"] == "controller_unknown"
    assert len(data.inputs) == 1
    fresh = bind(scene(), session="second")
    assert fresh.handle(command())["event"] == "wrong_session"
