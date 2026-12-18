import json
from types import SimpleNamespace

import pytest

from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_sim import isaac_lab, isaac_sim, mujoco
from cosi_ur7e import UR7e

CELL = Cell(
    ResourceMap(
        "run",
        (Interface("joint_states", "arm", "observe"),),
        {"arm": frozenset({"reader"})},
    ),
    {},
)
NAMES = ["ur_" + name for name in reversed(UR7e().describe().joints)]
ANGLES = [0.6, 0.5, 0.4, 0.3, 0.2, 0.1]


def test_named_simulation_readers_agree() -> None:
    names = ["base", *NAMES]
    model = SimpleNamespace(
        njnt=7,
        jnt_type=[0] + [3] * 6,
        jnt_qposadr=[0, 7, 8, 9, 10, 11, 12],
        joint=lambda i: SimpleNamespace(name=names[i]),
    )
    data = SimpleNamespace(model=model, time=0.125, qpos=[0] * 7 + ANGLES)
    values = [[0] * 7, [0.9, *ANGLES]]
    sim = SimpleNamespace(
        dof_names=names,
        dof_types=[SimpleNamespace(name="Translation")]
        + [SimpleNamespace(name="Rotation")] * 6,
        get_dof_positions=lambda: [
            SimpleNamespace(numpy=lambda v=v: v) for v in values
        ],
    )
    lab = SimpleNamespace(joint_names=names, data=SimpleNamespace(joint_pos=values))
    rows = [
        mujoco(data, run="trial"),
        isaac_sim(sim, run="trial", sim_time_s=0.125, environment=1),
        isaac_lab(lab, run="trial", sim_time_s=0.125, environment=1),
    ]
    data.qpos[-1] = values[1][-1] = -2
    assert len({r["clock_id"] for r in rows}) == 3
    for row in rows:
        pack = UR7e(topic=row["topic"], prefix="ur_")
        stream = pack.bind(CELL, "reader", [json.loads(json.dumps(row))])
        (sample,) = stream.samples
        assert sample.positions_rad == tuple(reversed(ANGLES))
        assert sample.source_ns == 125_000_000
        assert sample.clock_id != "monotonic"
        assert sample.received_ns > 0


def test_reset_or_clone_change_requires_new_binding() -> None:
    arm = SimpleNamespace(
        joint_names=NAMES, data=SimpleNamespace(joint_pos=[ANGLES, ANGLES])
    )

    def read(time: float, environment: int = 0, run: str = "one") -> dict:
        return isaac_lab(arm, run=run, sim_time_s=time, environment=environment)

    first = read(1)
    pack = UR7e(topic=first["topic"], prefix="ur_")
    for other in (read(0), read(2, 1), read(2, run="two")):
        stream = pack.bind(CELL, "reader", [first, other])
        next(stream.samples)
        with pytest.raises(ValueError):
            next(stream.samples)
    with pytest.raises(ValueError):
        read(0, -1)
    with pytest.raises(ValueError):
        read(float("nan"))
    with pytest.raises(ValueError):
        read(0, run="")
    arm.data.joint_pos = [[float("inf")] * 6]
    with pytest.raises(ValueError):
        read(0)
