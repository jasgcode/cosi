import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from cosi.supervisor import read_journal
from cosi.supervisor.replay import replay
from cosi_experiments.durable import trial
from cosi_experiments.storage_load import MIB, Load, LoadError, profile
from cosi_experiments.storage_stress import measure
from cosi_experiments.timing import breakdown, streak


def test_idle_creates_no_worker(tmp_path: Path) -> None:
    load = Load(tmp_path, "idle", "moderate", 5)
    with load:
        assert load.process is None
    assert load.metrics["operations"] == 0
    assert not list(tmp_path.iterdir())


def exercise(folder: Path, name: str) -> Load:
    load = Load(folder, name, "light", 5)
    with load:
        assert load.process is not None
    assert load.metrics["operations"] >= 1
    return load


def test_sequential_write_has_fixed_allocation(tmp_path: Path) -> None:
    load = exercise(tmp_path, "sequential-write")
    assert 0 < (tmp_path / "work.bin").stat().st_size <= 64 * MIB
    assert load.metrics["bytes"] == load.metrics["operations"] * MIB


def test_read_uses_prepared_file(tmp_path: Path) -> None:
    load = exercise(tmp_path, "sequential-read")
    assert (tmp_path / "work.bin").stat().st_size == 64 * MIB
    assert load.metrics["bytes"] >= MIB
    assert load.metrics["write_bytes"] == 0


def test_random_writes_stay_in_ring(tmp_path: Path) -> None:
    load = exercise(tmp_path, "random-write")
    assert 0 < (tmp_path / "work.bin").stat().st_size <= 64 * MIB
    assert load.metrics["bytes"] == 4096 * load.metrics["operations"]


def test_competing_commits_use_another_database(tmp_path: Path) -> None:
    journal = tmp_path / "trial.sqlite"
    journal.write_bytes(b"untouched")
    load = exercise(tmp_path, "competing-commit")
    with closing(sqlite3.connect(tmp_path / "competitor.sqlite")) as db:
        assert db.execute("SELECT value FROM counter").fetchone() == (
            load.metrics["operations"],
        )
    assert journal.read_bytes() == b"untouched"


def test_bursts_use_configured_size_and_interval(tmp_path: Path) -> None:
    load = exercise(tmp_path, "burst")
    assert profile("burst", "light").interval_ns == 1_000_000_000
    assert load.metrics["bytes"] == 8 * MIB * load.metrics["operations"]


def test_ready_means_first_operation_finished(tmp_path: Path) -> None:
    with Load(tmp_path, "sequential-write", "light", 5) as load:
        assert load.process and load.process.poll() is None
        assert (tmp_path / "work.bin").stat().st_size >= MIB


def test_normal_exit_stops_worker(tmp_path: Path) -> None:
    load = exercise(tmp_path, "random-write")
    assert load.process and load.process.returncode == 0


def test_interruption_reaps_worker(tmp_path: Path) -> None:
    load = Load(tmp_path, "random-write", "light", 5)
    with pytest.raises(KeyboardInterrupt), load:
        raise KeyboardInterrupt
    assert load.process and load.process.poll() is not None


def test_failed_worker_invalidates_trial(tmp_path: Path) -> None:
    load = Load(tmp_path, "random-write", "light", 5)
    with pytest.raises(LoadError), load:
        assert load.process
        load.process.kill()
        load.process.wait(timeout=3)


def test_phase_times_are_exclusive() -> None:
    spans = breakdown([(0, 0), (3, 2), (8, 6), (10, 7), (30, 8), (32, 10)])
    assert spans["commit_ns"] == 20
    assert spans["commit_cpu_ns"] == 1
    assert (
        sum(
            spans[k + "_ns"]
            for k in ("decision", "encoding", "transaction", "commit", "publication")
        )
        == spans["submission_ns"]
        == 32
    )
    assert spans["submission_cpu_ns"] == 10


def test_each_slot_has_one_outcome() -> None:
    result = trial(None, None, hz=100, count=6, samples=True)
    assert len(result["samples"]) == 6
    assert sum(result["outcomes"].values()) == 6
    assert [row["index"] for row in result["samples"]] == list(range(6))
    assert all(row["outcome"] for row in result["samples"])


def test_start_offset_preserves_period_and_expiry(tmp_path: Path) -> None:
    r = measure(
        tmp_path,
        None,
        "grouped",
        "idle",
        "moderate",
        100,
        6,
        offset_us=5000,
        samples=True,
    )
    assert r["offset_us"] == 5000
    slots = r["samples"]
    assert slots[-1]["scheduled_ns"] - slots[0]["scheduled_ns"] == 50_000_000
    history = read_journal(tmp_path / "trial.sqlite")
    proposals = [e for e in history.events if e["operation"] == "proposal"]
    assert proposals
    for event in proposals:
        slot = slots[int(event["request_id"])]
        assert (
            event["input"]["job"]["snapshot"]["fresh_until_ns"]
            == slot["scheduled_ns"] + 8_000_000
        )


def test_misses_include_unresolved_and_skipped_periods() -> None:
    assert (
        streak(["expired", "completed", "missed_period", "unresolved", "overrun"]) == 3
    )
    assert streak(["completed"]) == 0
    assert streak(["missed_period"] * 5) == 5


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict]:
    directory = tmp_path_factory.mktemp("loaded")
    result = measure(
        directory, None, "grouped", "competing-commit", "moderate", 50, 10, samples=True
    )
    return directory / "trial.sqlite", result


def test_approval_commits_before_any_release(recorded: tuple[Path, dict]) -> None:
    path, result = recorded
    approved = [r for r in result["samples"] if "commit_ns" in r]
    assert approved
    assert all(r["commit_end_ns"] <= r["dispatch_begin_ns"] for r in approved)
    assert len(approved) == sum(
        e["outcome"] == "approved" for e in read_journal(path).events
    )


def test_loaded_history_replays(recorded: tuple[Path, dict]) -> None:
    path, result = recorded
    history = read_journal(path)
    assert history.closed
    assert replay(history).checked == result["replayed"] == len(history.events)


def test_retirement_happens_under_load(recorded: tuple[Path, dict]) -> None:
    path, result = recorded
    assert result["retirement"] == "confirmed"
    assert result["load_metrics"]["operations"] > 0
    assert result["scheduled_to_install_us"] >= result["revoke_to_install_us"] >= 0
    assert read_journal(path).events[-1]["outcome"] == "confirmed"
