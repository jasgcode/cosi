from pathlib import Path

import pytest

from cosi_experiments.durable import trial


@pytest.mark.parametrize("mode", ["memory", "strict", "grouped"])
@pytest.mark.parametrize("rust", [False, True])
def test_trial_accounts_for_every_scheduled_attempt(
    binary: Path, tmp_path: Path, mode: str, rust: bool
) -> None:
    path = tmp_path / "trial.sqlite" if mode != "memory" else None
    result = trial(
        binary if rust else None, path, hz=50, count=6, grouped=mode == "grouped"
    )
    assert sum(result["outcomes"].values()) == 6
    assert result["starts"] <= result["released"] <= 6
    assert result["outcomes"].get("completed", 0) <= result["starts"]
    assert result["durable"] == (path is not None)
    assert result["mode"] == mode
    assert result["retirement"] == "confirmed"
    assert result["revoke_to_install_us"] <= result["scheduled_to_install_us"]
    if path:
        attempts = 6 - result["outcomes"].get("missed_period", 0)
        assert attempts <= result["commits"] <= attempts * 2
        assert result["peak_pending"] <= (2 if mode == "grouped" else 1)
        assert result["replayed"] >= attempts
        assert result["evidence_count"] == result["released"] + sum(
            n
            for outcome, n in result["outcomes"].items()
            if outcome.startswith("dispatch_")
        )
    else:
        assert result["commits"] == result["replayed"] == result["peak_pending"] == 0
