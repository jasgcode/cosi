from pathlib import Path

import pytest

from cosi_experiments.durable import trial


@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("rust", [False, True])
def test_trial_accounts_for_every_scheduled_attempt(
    binary: Path, tmp_path: Path, durable: bool, rust: bool
) -> None:
    path = tmp_path / "trial.sqlite" if durable else None
    result = trial(binary if rust else None, path, hz=50, count=6)
    assert sum(result["outcomes"].values()) == 6
    assert result["starts"] <= result["released"] <= 6
    assert result["outcomes"].get("completed", 0) <= result["starts"]
    assert result["durable"] == durable
    assert result["retirement"] == "confirmed"
