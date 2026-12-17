import doctest
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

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
        ("README.md", 1),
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
