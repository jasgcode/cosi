import json
from dataclasses import asdict, replace
from itertools import groupby
from pathlib import Path

import pytest

from cosi.execution.client import Message
from cosi.experiments import manifest
from cosi.experiments.manifest import load_plan, plan

FIXTURES = json.loads(
    (Path(__file__).parents[1] / "fixtures/experiments.json").read_text()
)
CASES = {case["id"]: case for case in FIXTURES["cases"]}
COMPARISON = FIXTURES["comparison"]


@pytest.mark.parametrize("case", FIXTURES["cases"][:14], ids=lambda c: c["id"])
def test_plan(case: Message, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = case["id"]
    source = {} if name == "minimal" else COMPARISON
    config = source | case.get("input", {})
    root = tmp_path / "study"
    if "error" in case and name not in ("duplicate_episode", "missing_condition"):
        with pytest.raises(ValueError, match=case["error"]):
            plan(root, config)
        assert not root.exists()
        return
    experiment = plan(root, config)
    rows = list(experiment.assignments())
    if "error" in case:
        if name == "duplicate_episode":
            rows[1] = replace(rows[1], episode_id=rows[0].episode_id)
        else:
            rows.pop()
        with pytest.raises(ValueError, match=case["error"]):
            experiment.validate(rows)
        return
    if "episodes" in case:
        assert len(rows) == case["episodes"] == len({row.episode_id for row in rows})
    if "groups" in case:
        assert len({row.pair_id for row in rows}) == case["groups"]
    if name == "minimal":
        assert experiment.backend == "python"
        assert experiment.episode(rows[0]).reference_rad == (0.5,) * 4 + (-0.5,) * 6
    elif name == "deterministic":
        other = tmp_path / "other"
        plan(other, config)
        for file in ("manifest.json", "assignments.jsonl"):
            assert (other / file).read_bytes() == (root / file).read_bytes()
    elif name == "matched_inputs":
        for _, group in groupby(rows, key=lambda r: r.pair_id):
            batch = [experiment.episode(row) for row in group]
            assert len({ep.reference_rad for ep in batch}) == 1
            assert {ep.condition for ep in batch} == {"stay", "copy", "switch"}
    elif name == "declared_difference":
        assert {experiment.episode(r).parameters["delay_ms"] for r in rows} == {0, 2}
    elif name == "changed_defaults":
        monkeypatch.setattr(manifest, "DEFAULTS", {"duration_ms": 40})
        assert load_plan(root).duration_ms == 10
    elif name == "round_trip":
        assert load_plan(root) == experiment
        assert [
            json.loads(line)
            for line in (root / "assignments.jsonl").read_text().splitlines()
        ] == [asdict(row) for row in rows]
        with (root / "assignments.jsonl").open("a") as stream:
            stream.write("{}\n")
        with pytest.raises(ValueError, match="assignment"):
            load_plan(root)
    assert not (root / "episodes").exists()


@pytest.mark.parametrize("name", ["never_launched", "setup_failure", "interruption"])
def test_missing_attempts(name: str, tmp_path: Path) -> None:
    from cosi.experiments import summarize
    from cosi.experiments.episode import EpisodeRecorder
    from cosi.kernel.resources import Cell, ResourceMap
    from cosi.supervisor import Journal, Supervisor
    from cosi_experiments.shared import SPACE
    from cosi_experiments.stream_setup import CELL, LIMITS

    root = tmp_path / "run"
    exp = plan(root, {})
    episode = exp.episode(next(exp.assignments()))
    if name != "never_launched":
        path = root / "episodes" / episode.episode_id
        path.parent.mkdir()
        rec = EpisodeRecorder(path, episode)
        if name == "setup_failure":
            rec.setup_failed("failed to open")
        else:
            resources = ResourceMap(
                episode.episode_id,
                tuple(CELL.resources.by_name.values()),
                CELL.resources.readers,
            )
            with Journal(rec.journal_path, build="test") as journal:
                Supervisor(
                    Cell(resources, CELL.ownership), SPACE, LIMITS, journal=journal
                )
            rec.finish(0, [], reason="intervention")
    result = summarize(root)
    assert result["planned"] == 1 and result["scored"] == 0
    assert result["counts"] == {CASES[name]["status"]: 1}


@pytest.mark.parametrize("backend", ["python", "rust"])
def test_retry_keeps_original(backend: str, binary: Path, tmp_path: Path) -> None:
    from cosi.experiments import retry, summarize
    from cosi.experiments.episode import EpisodeRecorder

    root = tmp_path / "run"
    exp = plan(root, {"backend": backend})
    ep = exp.episode(next(exp.assignments()))
    path = root / "episodes" / ep.episode_id
    path.parent.mkdir()
    EpisodeRecorder(path, ep).setup_failed("setup")
    original = (path / "evidence.json").read_bytes()
    retried = retry(root, ep.episode_id, binary=binary if backend == "rust" else None)
    assert retried.episode_id != ep.episode_id
    assert retried.parameters["retry_of"] == ep.episode_id
    assert (path / "evidence.json").read_bytes() == original
    result = summarize(root)
    assert result["counts"] == {CASES["retry_keeps_original"]["status"]: 1}
    assert result["retries"] == 1 and result["scored"] == 0


@pytest.mark.parametrize("backend", ["python", "rust"])
@pytest.mark.parametrize("name", ["matched_aggregation", "offline_rescore"])
def test_comparisons(
    name: str,
    backend: str,
    binary: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cosi.experiments import run, summarize
    from cosi.experiments.episode import EpisodeRecorder, read_episode
    from cosi.supervisor.replay import replay

    root = tmp_path / "run"
    exp = plan(root, COMPARISON | {"backend": backend})
    if name == "matched_aggregation":
        row = next(
            r
            for r in exp.assignments()
            if r.scenario == "right" and r.condition == "switch"
        )
        (root / "episodes").mkdir()
        EpisodeRecorder(
            root / "episodes" / row.episode_id, exp.episode(row)
        ).setup_failed("setup")
    result = run(root, binary=binary if backend == "rust" else None)
    assert result["planned"] == 6
    assert result["scored"] == (5 if name == "matched_aggregation" else 6)
    comp = result["comparisons"]["switch-stay"]
    assert comp["pairs"] == CASES[name]["pairs"]
    assert comp["delta_rad"] == pytest.approx(CASES[name]["delta_rad"])
    assert result["comparisons"]["copy-stay"] == {"pairs": 2, "delta_rad": 0}
    for row in exp.assignments():
        rec = read_episode(root / "episodes" / row.episode_id)
        assert rec.definition == exp.episode(row)
        if rec.history:
            assert replay(rec.history).closed
    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: pytest.fail("relaunched"))
    assert summarize(root) == result
    assert run(root, binary=binary if backend == "rust" else None) == result


def test_python_policy(tmp_path: Path) -> None:
    from cosi.experiments import Condition, Experiment, run
    from cosi.kernel.observations import Frame

    seen = []

    def follow(frame: Frame) -> float:
        seen.append(frame.value)
        return frame.value

    study = Experiment(
        conditions=(Condition("stay"), Condition("swap", successor="research-v1")),
        vary=("successor",),
    )
    result = run(study, output=tmp_path, policies={"research-v1": follow})
    assert seen == [-0.5]
    assert result["comparisons"]["swap-stay"]["delta_rad"] == pytest.approx(-0.125)
    assert (tmp_path / "results.jsonl").read_text().count("\n") == 2
    assert run(tmp_path) == result
    assert seen == [-0.5]


def test_lost_confirmation_counts_as_assigned(tmp_path: Path) -> None:
    from cosi.experiments import Condition, Experiment, run

    study = Experiment(
        conditions=(
            Condition("clean", successor="follow"),
            Condition("lost", successor="follow", drop_confirmation=True),
        ),
        vary=("drop_confirmation",),
    )
    result = run(study, output=tmp_path)
    assert result["scored"] == 2
    assert result["comparisons"]["lost-clean"]["delta_rad"] == pytest.approx(0.375)
    assert result["conditions"]["lost"]["blocked"] == 1


def test_missing_binding_fails_before_setup(tmp_path: Path) -> None:
    from cosi.experiments import Condition, Experiment, run

    exp = Experiment(
        conditions=(Condition("baseline"), Condition("changed", successor="lab-v1")),
        vary=("successor",),
    )
    with pytest.raises(ValueError, match="lab-v1"):
        run(exp, output=tmp_path)
    assert not list(tmp_path.glob("episodes/*"))


def test_agent_and_python_share_plan(tmp_path: Path) -> None:
    import subprocess

    folder = tmp_path / "study"
    config = tmp_path / "study.yaml"
    config.write_text("name: demo\nrepetitions: 2\n")

    def cli(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["cosi", *args], input=stdin, capture_output=True, text=True, cwd=tmp_path
        )

    human = cli("plan", "study.yaml", "--out", "study")
    assert human.returncode == 0 and "demo" in human.stdout
    machine = cli(
        "agent", "plan", "-", "--out", "study", stdin='{"name":"demo","repetitions":2}'
    )
    assert machine.returncode == 0
    assert (
        json.loads(machine.stdout)["plan_id"]
        == json.loads((folder / "manifest.json").read_text())["plan_id"]
    )
    assert load_plan(folder).count == 2
    assert not (folder / "episodes").exists()
    bad = cli("agent", "plan", "-", "--out", "invalid", stdin='{"duration_ms":0}')
    assert bad.returncode != 0 and "duration_ms" in json.loads(bad.stdout)["error"]
    assert not (tmp_path / "invalid").exists()
    assert json.loads(cli("agent", "run", "study").stdout)["scored"] == 2
    assert "2/2" in cli("summarize", "study").stdout


def test_saved_directory_is_reusable_from_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cosi.experiments import Experiment, run, summarize

    monkeypatch.chdir(tmp_path)
    first = run()
    assert first == summarize(first["directory"])
    assert first == run(first["directory"])
    with pytest.raises(ValueError, match="different plan"):
        run(Experiment(seed=9), output=first["directory"])
    assert first["directory"] != run()["directory"]


def test_changed_assignments_fail_before_launch(tmp_path: Path) -> None:
    from cosi.experiments import run

    plan(tmp_path, COMPARISON)
    path = tmp_path / "assignments.jsonl"
    path.write_bytes(path.read_bytes().replace(b"\n", b" \n"))
    with pytest.raises(ValueError, match="digest"):
        run(tmp_path)
    assert not (tmp_path / "episodes").exists()


def test_ambiguous_comparisons_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="comparison"):
        plan(
            tmp_path,
            {"conditions": [{"name": name} for name in ("c", "b-c", "a-b", "a")]},
        )
