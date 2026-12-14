import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cosi.kernel.step import (
    Event,
    Owned,
    RequestGrant,
    RetirementConfirmed,
    Revoke,
    Transferring,
    step,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "handoff.json"
HANDOFF = json.loads(FIXTURE.read_text(encoding="utf-8"))


def decode_event(event: dict[str, object]) -> Event:
    match event:
        case {"type": "revoke", "owner": str(owner)}:
            return Revoke(owner, successor="B")
        case {"type": "retirement_confirmed", "installed_generation": int(generation)}:
            return RetirementConfirmed(generation)
        case {"type": "request_grant", "candidate": str(candidate)}:
            return RequestGrant(candidate)
        case _:
            raise ValueError(f"Unknown handoff event {event!r}")


@pytest.mark.parametrize(
    "steps", [pytest.param(case["steps"], id=case["id"]) for case in HANDOFF["cases"]]
)
def test_handoff(steps: list[dict[str, Any]]) -> None:
    initial = HANDOFF["initial"]
    state = Owned(initial["owner"], initial["generation"])

    for index, item in enumerate(steps, start=1):
        assert ("event" in item) != ("drop" in item)
        if "event" in item:
            event = decode_event(item["event"])
            decision = step(state, event)
            if isinstance(event, RequestGrant):
                expected = "granted" if item["expect_grant"] else "refused"
                assert decision.outcome == expected, f"step {index}"
            if "expect_report" in item:
                assert decision.outcome == item["expect_report"], f"step {index}"
            state = decision.state

        owner = state.owner if isinstance(state, Owned) else "transferring"
        assert owner == item["expect_owner"], f"step {index}"


@given(
    generation=st.integers(min_value=1),
    attempts=st.integers(min_value=0, max_value=32),
)
def test_only_a_fresh_request_after_confirmation_can_succeed(
    generation: int, attempts: int
) -> None:
    initial = Owned("source", generation)
    pending = step(initial, Revoke("source", "next")).state
    assert isinstance(pending, Transferring)
    assert pending.target_generation == generation + 1
    for _ in range(attempts):
        refused = step(pending, RequestGrant("next"))
        assert refused.outcome == "refused"
        assert refused.state == pending
        pending = refused.state

    confirmed = step(pending, RetirementConfirmed(generation + 1))
    assert confirmed.outcome == "confirmed"
    assert isinstance(confirmed.state, Transferring)
    granted = step(confirmed.state, RequestGrant("next"))
    assert granted.outcome == "granted"
    assert granted.state == Owned("next", generation + 1)


def test_only_the_current_owner_can_be_revoked() -> None:
    owned = Owned("A", 7)
    assert step(owned, Revoke("other", "B")).state == owned
    assert step(owned, RequestGrant("B")).outcome == "refused"


def test_confirmation_before_revocation_cannot_authorize_a_transfer() -> None:
    owned = Owned("A", 7)
    unsolicited = step(owned, RetirementConfirmed(8))
    assert unsolicited.state == owned
    pending = step(unsolicited.state, Revoke("A", "B")).state
    assert step(pending, RequestGrant("B")).outcome == "refused"


def test_only_the_selected_successor_can_claim_a_confirmed_transfer() -> None:
    pending = step(Owned("A", 7), Revoke("A", "B")).state
    confirmed = step(pending, RetirementConfirmed(8)).state
    refused = step(confirmed, RequestGrant("C"))
    assert refused.outcome == "refused"
    assert refused.state == confirmed
    granted = step(refused.state, RequestGrant("B"))
    assert granted.state == Owned("B", 8)
    assert step(granted.state, RequestGrant("B")).outcome == "refused"


def test_late_stale_and_duplicate_reports_preserve_confirmation() -> None:
    pending = step(Owned("A", 7), Revoke("A", "B")).state
    confirmed = step(pending, RetirementConfirmed(8)).state
    duplicate = step(confirmed, RetirementConfirmed(8))
    assert duplicate.state == confirmed
    late = step(duplicate.state, RetirementConfirmed(6))
    assert late.outcome == "stale"
    assert late.state == confirmed
    assert step(late.state, RequestGrant("B")).outcome == "granted"


@pytest.mark.parametrize("already_confirmed", [False, True])
def test_ahead_report_blocks_the_pending_transfer(already_confirmed: bool) -> None:
    pending = step(Owned("A", 7), Revoke("A", "B")).state
    if already_confirmed:
        pending = step(pending, RetirementConfirmed(8)).state

    ahead = step(pending, RetirementConfirmed(9))
    assert ahead.outcome == "blocked"
    assert step(ahead.state, RequestGrant("B")).outcome == "refused"
    delayed = step(ahead.state, RetirementConfirmed(8))
    assert step(delayed.state, RequestGrant("B")).outcome == "refused"
