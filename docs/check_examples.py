import doctest
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def blocks(guide: str, language: str) -> list[str]:
    markdown = (ROOT / guide).read_text()
    return re.findall(
        rf"^```{language}\n(.*?)^```$", markdown, re.MULTILINE | re.DOTALL
    )


@pytest.fixture(autouse=True)
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    ("guide", "count"),
    [
        ("docs/index.md", 1),
        ("packs/realsense/README.md", 1),
        ("README.md", 1),
        ("docs/python.md", 2),
        ("docs/researcher.md", 2),
        ("docs/reference/command-lifecycle.md", 3),
    ],
)
def test_python_guide(guide: str, count: int) -> None:
    snippets = blocks(guide, "python")
    assert len(snippets) == count
    session: dict[str, Any] = {}
    for number, code in enumerate(snippets, 1):
        exec(compile(code, f"{guide} example {number}", "exec"), session)


def test_decision_tree() -> None:
    guide = ROOT / "docs/implementation-decision-tree.md"
    failures, attempted = doctest.testfile(str(guide), module_relative=False)
    assert attempted > 0 and failures == 0


def test_recorded_arm(monkeypatch: pytest.MonkeyPatch) -> None:
    sample, replay = blocks("packs/ur7e/README.md", "python")
    session: dict[str, Any] = {}
    exec(sample, session)
    capture = Path("recording.jsonl")
    row = session["row"] | {"positions": [0.0] * 6}
    capture.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr("builtins.input", lambda _: str(capture))
    exec(replay, session)
    assert session["sample"].positions_rad == (0.0,) * 6


def test_agent_runbook(tmp_path: Path) -> None:
    plan, run = blocks("docs/agent.md", "bash")
    output = subprocess.check_output(
        ["bash", "-eu", "-c", plan + "\n" + run],
        env={**os.environ, "TMPDIR": str(tmp_path)},
        text=True,
        timeout=30,
    )
    responses = [json.loads(line) for line in output.splitlines()]
    assert all(r["version"] == 1 and r["ok"] for r in responses)
    planned, result, offline = responses
    assert planned["planned"] == result["scored"] == 2
    assert result == offline
    assert result["comparisons"]["lost-confirmed"] == {"pairs": 1, "delta_rad": 0.5}


def test_rviz_profile() -> None:
    from cosi_realsense import RealSense

    profile = yaml.safe_load((ROOT / "packs/rviz/ur7e-realsense.rviz").read_text())
    manager = profile["Visualization Manager"]
    displays = {d["Name"]: d for d in manager["Displays"] if d["Enabled"]}
    assert manager["Global Options"]["Fixed Frame"] == "base_link"
    assert displays["UR7e"]["Description Topic"]["Value"] == "/robot_description"
    for role in ("wrist", "overhead"):
        device = RealSense("test", f"/lab/{role}", ("rgb",))
        topic = displays[f"{role.title()} RGB"]["Topic"]
        assert topic["Value"] == device.topic("rgb")
        assert topic["Reliability Policy"] == "Best Effort"
    assert {tool["Class"] for tool in manager["Tools"]} <= {
        "rviz_default_plugins/MoveCamera",
        "rviz_default_plugins/Select",
        "rviz_default_plugins/FocusCamera",
    }


def test_sim_replay() -> None:
    from types import SimpleNamespace

    from cosi_ur7e import UR7e

    capture, _, _, save = blocks("packs/sim/README.md", "py")
    names = UR7e().describe().joints
    model = SimpleNamespace(
        njnt=6,
        jnt_type=[3] * 6,
        jnt_qposadr=range(6),
        joint=lambda i: SimpleNamespace(name="ur_" + names[i]),
    )
    session = {"data": SimpleNamespace(model=model, qpos=range(6), time=0.125)}
    exec(capture, session)
    exec(save, session)
    replay, _, _, _ = blocks("packs/sim/README.md", "python")
    reader: dict[str, Any] = {}
    exec(replay, reader)
    assert reader["sample"].positions_rad == tuple(range(6))


def test_sim_lockstep() -> None:
    _, lockstep, twin, stand_in = blocks("packs/sim/README.md", "python")
    session: dict[str, Any] = {}
    exec(compile(lockstep, "packs/sim/README.md lockstep example", "exec"), session)
    compile(twin, "packs/sim/README.md twin example", "exec")
    exec(compile(stand_in, "packs/sim/README.md stand-in", "exec"), session)
    assert session["pack"].now_ns == session["hold_ns"]
    assert session["pack"].state["tick"] == 10


def test_exam_replay() -> None:
    packet = dict(
        protocol="eai-standard/3.0",
        run="attempt-01",
        robot="toy",
        setting="standard",
        layout=["j0"],
        native_actions=["joint_position"],
        reset_budget=0,
        counter="control_steps",
        steps=5,
        received_ns=100,
        values=[0.25],
        done=False,
    )
    Path("exam.jsonl").write_text(json.dumps(packet) + "\n")
    (replay,) = blocks("packs/efe/README.md", "python")
    reader: dict[str, Any] = {}
    exec(replay, reader)
    assert reader["sample"].values == (0.25,)
    assert reader["description"].layout == ("j0",)
