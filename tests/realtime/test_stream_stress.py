from pathlib import Path

import pytest

from cosi_experiments.stream_setup import target
from cosi_experiments.stream_stress import extrapolate


def test_target_reversals() -> None:
    assert target(0) == pytest.approx(-0.8)
    assert target(500_000_000) == pytest.approx(0.0)
    assert target(1_000_000_000) == pytest.approx(0.8)
    assert target(1_500_000_000) == pytest.approx(0.0)
    assert target(2_000_000_000) == pytest.approx(-0.8)
    assert target(2_500_000_000) == pytest.approx(0.0)
    assert target(3_000_000_000) == pytest.approx(0.8)


def test_extrapolate_across_reversal() -> None:
    pts = (
        (750_000_000, target(750_000_000)),
        (1_000_000_000, target(1_000_000_000)),
    )
    assert extrapolate(pts, 1_100_000_000) == pytest.approx(0.96)


def test_extrapolate_clipping() -> None:
    assert extrapolate(((0, 0.0), (1_000_000_000, 0.8)), 2_000_000_000) == 1.0
    assert extrapolate(((0, 0.0), (1_000_000_000, -0.8)), 2_000_000_000) == -1.0
    assert extrapolate(((0, 1.5),), 100) == 1.0
    assert extrapolate(((0, -1.5),), 100) == -1.0


def test_extrapolate_temporal_behavior() -> None:
    pts = (
        (0, -0.8),
        (500_000_000, 0.0),
        (1_000_000_000, 0.4),
    )
    assert extrapolate(pts, 1_250_000_000) == pytest.approx(0.6)
    assert extrapolate(pts, 1_000_000_000) == pytest.approx(0.4)
    assert extrapolate(((100, 0.25),), 500) == pytest.approx(0.25)
    assert extrapolate(((100, 0.1), (100, 0.3)), 500) == pytest.approx(0.3)
    assert extrapolate(((200, 0.1), (100, 0.3)), 500) == pytest.approx(0.3)
    with pytest.raises(ValueError):
        extrapolate((), 0)


@pytest.mark.parametrize("strategy", ["serial", "fifo", "latest", "history"])
def test_replay_full_window(strategy: str) -> None:
    from cosi_experiments.stream_stress import Trial, replay

    row = replay(Trial(strategy, 60, 100, 3000, 250, 1), None)
    assert row["frames"] == 180
    assert 0 < row["starts"] <= row["inferences"] <= 30
    assert row["starts"] + sum(row["refusals"].values()) == row["inferences"]
    assert row["age_us"]["max"] <= 249000
    assert row["reversals"] == 3
    assert row["tracking_mae"] >= 0


def test_replay_all_results_stale() -> None:
    from cosi_experiments.stream_stress import Trial, replay

    row = replay(Trial("latest", 60, 200, 3000, 100, 1), None)
    assert row["starts"] == 0
    assert row["refusals"]["stale"] == 15
    assert row["missed_reversals"] == 3
    assert row["tracking_mae"] > 0.35


@pytest.mark.parametrize("age,delay", [(104, 5), (250, 9)])
def test_replay_delay_does_not_wedge_executor(age: int, delay: int) -> None:
    from cosi_experiments.stream_stress import Trial, replay

    row = replay(Trial("latest", 60, 100, 3000, age, delay), None)
    assert row["starts"] == 0
    assert row["refusals"]["expired"] > 1


@pytest.mark.parametrize("rust", [False, True])
def test_live_trial(binary: Path, rust: bool) -> None:
    from cosi_experiments.stream_stress import Trial, live

    row = live(Trial("latest", 120, 20, 500, 250, 1), binary if rust else None)
    assert row["frames"] + row["skipped_captures"] == 60
    assert row["unused_frames"] > 0
    assert 0 < row["starts"] <= row["inferences"]
    assert row["age_us"]["max"] < 250000


def test_history_allows_one_missed_frame_at_fractional_period() -> None:
    from cosi_experiments.stream_stress import Run, Trial

    trial = Trial("history", 120, 20, 1000, 250, 1)
    run = Run(trial, 0)
    for seq, at in [(2, 8_333_333), (4, 25_000_000)]:
        assert run.buffer.publish(trial.frame(seq, 0, at)) == "accepted"
    assert run.select(25_000_000) is not None
