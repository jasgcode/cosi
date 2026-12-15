from pathlib import Path

import pytest

SPEC = Path(__file__).resolve().parents[1] / "spec"


def read_config(name: str) -> list[str]:
    lines = (SPEC / name).read_text(encoding="utf-8").splitlines()
    return [
        line.strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith(r"\*")
    ]


@pytest.mark.parametrize(
    "name",
    [
        "NoOldWorkAfterGrant",
        "GrantNeedsConfirmation",
        "EligibilityMatchesReport",
        "StartNeedsGrant",
        "ExpiryBlocksExecution",
    ],
)
def test_handoff_checks_required_invariant(name: str) -> None:
    assert f"INVARIANT {name}" in read_config("Handoff.cfg")


def test_broken_model_disables_only_the_generation_check() -> None:
    normal = read_config("Handoff.cfg")
    enabled = "CONSTANT CheckGeneration = TRUE"
    assert normal.count(enabled) == 1
    expected = normal.copy()
    expected[normal.index(enabled)] = "CONSTANT CheckGeneration = FALSE"
    assert read_config("HandoffBroken.cfg") == expected
