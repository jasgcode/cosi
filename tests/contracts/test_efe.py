import json
from types import SimpleNamespace
from typing import Any

import pytest

from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_efe import bind, capture

CELL = Cell(
    ResourceMap(
        "run",
        (Interface("efe.proprio", "robot", "observe"),),
        {"robot": frozenset({"reader"})},
    ),
    {},
)


class Client:
    def __init__(self, realtime: bool = False):
        self.description = dict(
            protocol="eai-standard/3.0",
            robot="toy",
            timing={"realtime": realtime, "slowdown": 2},
            budget={"reset": 0},
            proprio_layout=["j0", "j1"],
            action_types={"native": {"dim": 2, "units": "m"}, "not_yet": ["ee_pose"]},
        )
        self.meta: dict[str, Any] = dict(
            ok=True,
            done=False,
            control_steps=3,
            sim_time_s=0.15,
            time_s=9.5,
            time_left_s=10.5,
            proprio={"layout": ["j0", "j1"], "now": [0.1, -0.2]},
            success=True,
        )
        self.calls = 0

    def spec(self) -> dict:
        return self.description

    def get_obs(self, *, cameras: list, last_s: float) -> SimpleNamespace:
        assert cameras == [] and last_s == 0
        self.calls += 1
        return SimpleNamespace(meta=self.meta)


@pytest.mark.parametrize("setting", ["standard", "realtime"])
def test_exam_native_observations(setting: str) -> None:
    client = Client(setting == "realtime")
    packet = capture(client, run="trial")
    assert "success" not in json.dumps(packet)
    client.meta["proprio"]["now"][0] = 10
    stream = bind(CELL, "reader", [json.loads(json.dumps(packet))], setting=setting)
    assert stream.binding.session == "run"
    assert stream.binding.resource == "robot"
    assert stream.binding.actor == "reader"
    assert stream.binding.interface == "efe.proprio"
    assert stream.binding.description.robot == "toy"
    assert stream.binding.description.native_actions == ("native",)
    assert stream.binding.description.reset_budget == 0
    assert stream.binding.description.slowdown == (2 if setting == "realtime" else None)
    (sample,) = stream.samples
    assert sample.values == (0.1, -0.2)
    assert sample.steps == 3
    assert sample.sim_time_s == 0.15
    assert (sample.time_s, sample.time_left_s) == (9.5, 10.5)
    assert not sample.done
    assert client.calls == 1


def test_exam_checks_permission_and_setting_before_observing() -> None:
    client = Client()
    for actor, mode, reason in [
        ("other", "standard", PermissionError),
        ("reader", "privileged", ValueError),
    ]:
        with pytest.raises(reason):
            bind(
                CELL,
                actor,
                (capture(client, run="trial") for _ in range(1)),
                setting=mode,
            )
    assert client.calls == 0
    client.description["protocol"] = "eai-standard/2.0"
    with pytest.raises(ValueError):
        capture(client, run="trial")
    assert client.calls == 0


def test_exam_rejects_mixed_runs_and_invalid_evidence() -> None:
    client = Client()
    first = capture(client, run="trial")
    with pytest.raises(ValueError):
        bind(CELL, "reader", [first], setting="realtime")
    for other in (
        capture(client, run="other"),
        first | {"steps": 2},
        first | {"layout": ["j1", "j0"]},
        first | {"values": [0, float("nan")]},
        first | {"values": [1]},
        first | {"received_ns": 0},
    ):
        samples = bind(CELL, "reader", [first, other], setting="standard").samples
        next(samples)
        with pytest.raises(ValueError):
            next(samples)
    client.meta["proprio"]["layout"] = ["j1", "j0"]
    with pytest.raises(ValueError):
        capture(client, run="trial")


def test_terminal_exam_sample_stops_polling() -> None:
    client = Client()
    client.meta["done"] = True
    client.meta.pop("sim_time_s")
    stream = bind(
        CELL,
        "reader",
        (capture(client, run="trial") for _ in range(2)),
        setting="standard",
    )
    samples = list(stream.samples)
    assert len(samples) == client.calls == 1
    assert samples[0].done and samples[0].sim_time_s is None
