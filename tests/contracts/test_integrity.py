import json
from dataclasses import replace
from pathlib import Path
from shutil import copyfile, copytree

import pytest

from cosi.experiments import Experiment, Scenario, run, summarize
from cosi.experiments.episode import MS, read_episode, score


@pytest.fixture(scope="module", params=["python", "rust"])
def recording(
    request: pytest.FixtureRequest,
    binary: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    root = tmp_path_factory.mktemp("recording")
    result = run(
        Experiment(backend=request.param),
        output=root,
        binary=binary if request.param == "rust" else None,
    )
    assert result["conditions"]["stay"]["mae_rad"] == 0.325
    return root


@pytest.fixture
def study(recording: Path, tmp_path: Path) -> Path:
    return copytree(recording, tmp_path / "study")


def episode(root: Path) -> Path:
    return root / "episodes" / "ep-00000001"


@pytest.mark.parametrize("swap", ["evidence", "journal", "both", "whole_attempt"])
def test_foreign_evidence(study: Path, swap: str, binary: Path) -> None:
    other = study.parent / "other"
    backend = read_episode(episode(study)).definition.backend
    amplitude = 0.9 if swap == "both" else 0.5
    run(
        Experiment(backend=backend, scenarios=(Scenario("reversal", amplitude),)),
        output=other,
        binary=binary if backend == "rust" else None,
    )
    if swap == "whole_attempt":
        copytree(episode(other), episode(study), dirs_exist_ok=True)
    else:
        if swap in ("evidence", "both"):
            copyfile(episode(other) / "evidence.json", episode(study) / "evidence.json")
        if swap in ("journal", "both"):
            copyfile(
                episode(other) / "decisions.sqlite", episode(study) / "decisions.sqlite"
            )
    with pytest.raises(ValueError, match="identity|session|journal|another"):
        summarize(study)


@pytest.mark.parametrize("at_ns", [2 * MS, 5 * MS - 1, 7 * MS + 1, 8 * MS])
def test_impossible_start(study: Path, at_ns: int) -> None:
    path = episode(study) / "evidence.json"
    data = json.loads(path.read_text())
    key = 1 if at_ns > 5 * MS else 2
    report = next(
        r for r in data["observer"] if r["event"] == "started" and r["id"] == key
    )
    report.update(at_ns=at_ns, received_ns=max(at_ns, report["received_ns"]))
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="start"):
        summarize(study)


@pytest.mark.parametrize(
    "change",
    [
        {"source": "unrelated"},
        {"received_ns": 0},
        {"clock_id": "ros"},
        {"value": float("nan")},
        {"sequence": False},
    ],
    ids=["sensor", "receipt", "clock", "nonfinite", "sequence"],
)
def test_invalid_final_measurement(study: Path, change: dict) -> None:
    path = episode(study) / "evidence.json"
    data = json.loads(path.read_text())
    data["final"].update({"value": -0.5} | change)
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="joint measurement"):
        summarize(study)


def test_in_memory_record_checks(study: Path) -> None:
    record = read_episode(episode(study))
    assert record.final
    with pytest.raises(ValueError, match="joint measurement"):
        score(replace(record, final=replace(record.final, source="other", value=-0.5)))
    assert score(replace(record, final=None)).task == "unknown"
    assert (
        score(
            replace(
                record,
                final=replace(
                    record.final, received_ns=record.definition.cutoff_ns + 1
                ),
            )
        ).task
        == "unknown"
    )


def test_changed_assignment_cannot_be_rescored_directly(study: Path) -> None:
    path = episode(study) / "assignment.json"
    data = json.loads(path.read_text())
    data["tolerance_rad"] = 1
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="another"):
        read_episode(episode(study))


def test_unbound_evidence_is_not_silently_adopted(study: Path) -> None:
    marker = study / "run.json"
    marker.unlink(missing_ok=True)
    with pytest.raises(ValueError, match="identity"):
        summarize(study)
    assert not marker.exists()


def test_impossible_input_age(study: Path) -> None:
    record = read_episode(episode(study))
    assert record.history
    first = record.history.events[0]
    frame = first["input"]["job"]["snapshot"]["frames"][0]
    frame.update(captured_ns=2 * MS, received_ns=2 * MS)
    with pytest.raises(ValueError, match="input"):
        score(record)


def test_malformed_final_is_not_missing(study: Path) -> None:
    path = episode(study) / "evidence.json"
    data = json.loads(path.read_text())
    data["final"] = {}
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="joint measurement"):
        read_episode(episode(study))


def test_in_memory_assignment_is_bound_to_history(study: Path) -> None:
    record = read_episode(episode(study))
    changed = replace(record.definition, tolerance_rad=1.0)
    with pytest.raises(ValueError, match="identity|journal"):
        score(replace(record, definition=changed))


def test_failure_keeps_last_export_and_cleans_up(study: Path) -> None:
    path = episode(study) / "evidence.json"
    data = json.loads(path.read_text())
    data["initialized"] = False
    path.write_text(json.dumps(data))
    last = (study / "results.jsonl").read_bytes()
    with pytest.raises(ValueError, match="journal|initialization"):
        run(study)
    assert (study / "results.jsonl").read_bytes() == last
    assert not list(study.glob(".results-*.tmp"))


def test_retry_preserves_run_with_distinct_session(study: Path, binary: Path) -> None:
    from cosi.experiments import retry

    original = read_episode(episode(study))
    retried = retry(
        study,
        original.definition.episode_id,
        binary=binary if original.definition.backend == "rust" else None,
    )
    other = read_episode(study / "retries" / retried.episode_id)
    assert other.run == original.run
    assert other.session != original.session
    assert score(other).tracking_mae_rad == score(original).tracking_mae_rad
    assert summarize(study)["scored"] == 1
