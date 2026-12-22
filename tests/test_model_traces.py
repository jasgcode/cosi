import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from cosi.kernel.step import (
    Event,
    Owned,
    RequestGrant,
    RetirementConfirmed,
    Revoke,
    State,
    step,
)

ROOT = Path(__file__).resolve().parents[1]
PACK_ACTIONS = {
    "Deliver42",
    "End42",
    "ExpireWatchdog",
    "InvalidateOldGeneration",
    "Start43",
}


def supervisor_event(action: str, after: dict[str, Any]) -> tuple[Event, str] | None:
    match action:
        case "RevokeA":
            return Revoke("A", successor="B"), "revoked"
        case "ReceiveStaleConfirmation":
            return RetirementConfirmed(7), "stale"
        case "RefuseAfterStale":
            return RequestGrant("B"), "refused"
        case "ReportRetirement" if after["report"] == "confirmed":
            return RetirementConfirmed(after["generation"]), "confirmed"
        case "ReportRetirement" if after["report"] == "lost":
            return None
        case "GrantB":
            return RequestGrant("B"), "granted"
        case _ if action in PACK_ACTIONS:
            return None
    raise ValueError(f"Unmapped model action {action!r}")


def assert_kernel_matches(state: State, model: dict[str, Any]) -> None:
    if isinstance(state, Owned):
        assert (state.owner, state.generation) == (model["owner"], model["generation"])
    else:
        assert model["owner"] == "transferring"
    can_grant = model["owner"] == "transferring" and model["eligible"]
    assert (step(state, RequestGrant("B")).outcome == "granted") == can_grant


@pytest.mark.parametrize(
    ("config", "violated", "last_owner"),
    [
        ("HandoffBroken.cfg", "NoOldWorkAfterGrant", "B"),
        ("Handoff.cfg", "NoSuccessfulHandoff", "B"),
        ("Handoff.cfg", "NoGrantAfterStaleRefusal", "B"),
        ("Handoff.cfg", "NoLostReport", "transferring"),
        ("Handoff.cfg", "NoStartInRevocationGap", "transferring"),
        ("Handoff.cfg", "NoExpiryDuringTransfer", "transferring"),
    ],
)
def test_kernel_follows_model_counterexample(
    config: str, violated: str, last_owner: str, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    command = ["tlx", "check", "spec/Handoff.tla", "-config", f"spec/{config}"]
    command += ["-workers", "1", "-interp", "-dumpTrace", "json", str(trace)]
    if config == "Handoff.cfg":
        command += ["-inv", violated]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 12, result.stdout + result.stderr
    assert f"Invariant {violated} is violated." in result.stdout

    transitions = json.loads(trace.read_text())["counterexample"]["action"]
    initial = transitions[0][0][1]
    state: State = Owned(initial["owner"], initial["generation"])
    assert_kernel_matches(state, initial)
    for _, action, (_, after) in transitions:
        if mapped := supervisor_event(action["name"], after):
            event, outcome = mapped
            decision = step(state, event)
            assert decision.outcome == outcome, action["name"]
            state = decision.state
        assert_kernel_matches(state, after)
    assert after["owner"] == last_owner
