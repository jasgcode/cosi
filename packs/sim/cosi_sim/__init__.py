from collections.abc import Iterable
from math import isfinite
from time import monotonic_ns
from typing import Any

MJ_JNT_HINGE = 3


def _packet(
    backend: str,
    run: str,
    environment: int,
    sim_time_s: float,
    joints: Iterable[tuple[str, float]],
) -> dict[str, Any]:
    if not isinstance(run, str) or not run.strip():
        raise ValueError("missing simulation run")
    if type(sim_time_s) not in (float, int) or not 0 <= sim_time_s < 2**64 / 1e9:
        raise ValueError("invalid simulation time")
    positions: dict[str, float] = {}
    for name, raw in joints:
        if not isinstance(name, str) or not name or name in positions:
            raise ValueError("invalid or duplicate joint")
        value = float(raw)
        if isinstance(raw, (str, bytes, bool)) or not isfinite(value):
            raise ValueError("invalid joint position")
        positions[name] = value
    if not positions:
        raise ValueError("no named joint positions")
    source = f"{backend}:{environment}:{run}"
    return dict(
        topic=f"/sim/{backend}/{environment}/joint_states",
        publishers=1,
        source_id=source,
        clock_id=f"simulation:{source}",
        source_ns=round(sim_time_s * 1e9),
        received_ns=monotonic_ns(),
        names=list(positions),
        positions=list(positions.values()),
    )


def mujoco(data: Any, *, run: str) -> dict[str, Any]:
    model = data.model
    joints = (
        (name, data.qpos[model.jnt_qposadr[i]])
        for i in range(model.njnt)
        if model.jnt_type[i] == MJ_JNT_HINGE and (name := model.joint(i).name)
    )
    return _packet("mujoco", run, 0, data.time, joints)


def _row(values: Any, environment: int) -> list[float]:
    if type(environment) is not int or not 0 <= environment < len(values):
        raise ValueError("invalid environment index")
    row = values[environment]
    if hasattr(row, "detach"):
        row = row.detach().cpu()
    if hasattr(row, "numpy"):
        row = row.numpy()
    return list(row)


def isaac_sim(
    articulation: Any, *, run: str, sim_time_s: float, environment: int
) -> dict[str, Any]:
    positions = _row(articulation.get_dof_positions(), environment)
    dofs = zip(articulation.dof_names, articulation.dof_types, positions, strict=True)
    joints = ((name, pos) for name, kind, pos in dofs if kind.name == "Rotation")
    return _packet("isaac_sim", run, environment, sim_time_s, joints)


def isaac_lab(
    articulation: Any, *, run: str, sim_time_s: float, environment: int
) -> dict[str, Any]:
    positions = articulation.data.joint_pos
    positions = getattr(positions, "torch", positions)
    joints = zip(articulation.joint_names, _row(positions, environment), strict=True)
    return _packet("isaac_lab", run, environment, sim_time_s, joints)
