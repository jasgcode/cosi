import json
import sys
from collections.abc import Callable
from importlib import import_module
from math import isfinite
from typing import Any

JOINT = 0
JOINT_IN_PARENT = 1
HINGE = 3
AFFINE = 1
DISABLE_ACTUATION = 1 << 11


def _servo(model: Any, index: int, limits: list[float]) -> int:
    matches = [
        a
        for a in range(model.nu)
        if model.actuator_trntype[a] in (JOINT, JOINT_IN_PARENT)
        and model.actuator_trnid[a][0] == index
    ]
    if len(matches) != 1:
        raise ValueError("expected one joint transmission")
    a = matches[0]
    gain = model.actuator_gainprm[a][0]
    offset, bias, damping = model.actuator_biasprm[a][:3]
    if not (
        model.actuator_trntype[a] == JOINT
        and model.actuator_gear[a][0] == 1
        and model.actuator_dyntype[a] == 0
        and model.actuator_gaintype[a] == 0
        and model.actuator_biastype[a] == AFFINE
        and isfinite(gain)
        and gain > 0
        and offset == 0
        and bias == -gain
        and isfinite(damping)
        and damping <= 0
        and not model.opt.disableflags & DISABLE_ACTUATION
        and not model.opt.disableactuator & (1 << int(model.actuator_group[a]))
    ):
        raise ValueError("expected an enabled radian position servo")
    for limited, bounds in (
        (model.jnt_limited[index], model.jnt_range[index]),
        (model.actuator_ctrllimited[a], model.actuator_ctrlrange[a]),
    ):
        if limited and not bounds[0] <= limits[0] <= limits[1] <= bounds[1]:
            raise ValueError("joint space exceeds native limits")
    return a


def _read(values: Any, indices: list[int]) -> list[float]:
    result = [float(values[i]) for i in indices]
    if not all(map(isfinite, result)):
        raise ValueError("nonfinite simulation state")
    return result


class Plant:
    def __init__(self, data: Any, step: Callable[[Any, Any], None]):
        self.data = data
        self.step = step
        self.tick = 0
        self.time = 0.0
        self.session: str | None = None

    def _bind(self, msg: dict) -> None:
        model = self.data.model
        dt = model.opt.timestep
        self.dt_ns = round(dt * 1e9)
        if self.dt_ns <= 0 or self.dt_ns / 1e9 != dt or self.data.time != 0:
            raise ValueError("expected zero origin and whole nanosecond timestep")
        names = {model.joint(i).name: i for i in range(model.njnt)}
        self.actuators: list[int] = []
        self.q: list[int] = []
        self.v: list[int] = []
        self.limits = msg["limits_rad"]
        for name, bounds in zip(msg["joints"], self.limits, strict=True):
            if name not in names or model.jnt_type[names[name]] != HINGE:
                raise ValueError(f"missing hinge joint {name}")
            index = names[name]
            self.actuators.append(_servo(model, index, bounds))
            self.q.append(int(model.jnt_qposadr[index]))
            self.v.append(int(model.jnt_dofadr[index]))
        self.session = msg["session"]

    def _write(self, values: list[float]) -> None:
        for a, value in zip(self.actuators, values, strict=True):
            model = self.data.model
            lo, hi = model.actuator_ctrlrange[a]
            if model.actuator_ctrllimited[a] and not lo <= value <= hi:
                raise ValueError("unrepresentable control")
        for a, value in zip(self.actuators, values, strict=True):
            self.data.ctrl[a] = value

    def handle(self, msg: dict) -> dict:
        data = self.data
        applied = None
        if self.session is None and msg["op"] == "bind":
            self._bind(msg)
        elif (
            msg["op"] == "step"
            and self.session is not None
            and msg["session"] == self.session
            and msg["tick"] == self.tick
            and data.time == self.time
            and data.model.opt.timestep == self.dt_ns / 1e9
        ):
            values = msg["positions_rad"]
            if not all(
                lo <= x <= hi for x, (lo, hi) in zip(values, self.limits, strict=True)
            ):
                raise ValueError("target outside binding")
            self._write(values)
            self.step(data.model, data)
            self.time += self.dt_ns / 1e9
            applied = _read(data.ctrl, self.actuators)
            if data.time != self.time or applied != values:
                raise ValueError("unexpected simulator clock or control")
            self.tick += 1
            if msg["release"]:
                self._write(_read(data.qpos, self.q))
        else:
            raise ValueError("invalid simulation session or tick")
        return dict(
            session=self.session,
            tick=self.tick,
            timestep_ns=self.dt_ns,
            positions_rad=_read(data.qpos, self.q),
            velocities_rad_s=_read(data.qvel, self.v),
            controls_rad=_read(data.ctrl, self.actuators),
            applied_rad=applied,
        )


def main() -> None:
    mj = import_module("mujoco")
    model = mj.MjModel.from_xml_path(sys.argv[1])
    data = mj.MjData(model)
    mj.mj_resetDataKeyframe(model, data, model.key(sys.argv[2]).id)
    plant = Plant(data, mj.mj_step)
    for line in sys.stdin:
        try:
            result = plant.handle(json.loads(line))
        except ValueError as error:
            print(json.dumps({"error": str(error)}), flush=True)
            return
        print(json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
