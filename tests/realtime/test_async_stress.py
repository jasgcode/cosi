from collections import Counter, defaultdict
from unittest.mock import Mock

import pytest

from cosi.execution.simulation import Simulation
from cosi_experiments.async_stress import evidence, trials

EXPECTED_CONFIGS = {
    ("python", False),
    ("python", True),
    ("rust", False),
    ("rust", True),
}


@pytest.mark.parametrize(
    ("mode", "expected_cases"),
    [
        ("load", {(10, False), (20, False)}),
        ("heartbeat", {(1, False), (1, True), (2, False), (2, True)}),
        ("cancel", {(1, False), (2, False)}),
        ("freeze", {(1, False), (2, False)}),
    ],
)
def test_four_configs_per_group_and_balance(
    mode: str,
    expected_cases: set[tuple[int, bool]],
) -> None:
    repeats = 8
    rows = list(trials(mode, [10, 20], [1, 2], repeats))
    groups: dict[tuple[int, int, bool], list[tuple[str, bool]]] = defaultdict(list)
    for rep, value, renew, engine, asynchronous in rows:
        groups[(rep, value, renew)].append((engine, asynchronous))

    expected_groups = {
        (rep, value, renew) for rep in range(repeats) for value, renew in expected_cases
    }
    assert set(groups) == expected_groups

    positions: dict[tuple[int, bool], dict[tuple[str, bool], Counter[int]]] = (
        defaultdict(lambda: defaultdict(Counter))
    )
    for (_, value, renew), configs in groups.items():
        assert len(configs) == 4
        assert set(configs) == EXPECTED_CONFIGS
        for pos, cfg in enumerate(configs):
            positions[(value, renew)][cfg][pos] += 1

    for case in expected_cases:
        for cfg in EXPECTED_CONFIGS:
            counts = positions[case][cfg]
            assert all(counts[pos] == repeats // 4 for pos in range(4))


def test_evidence_uses_command_expiry() -> None:
    history = dict(
        starts=[dict(id=42, expires_ns=20)],
        events=[
            dict(event="started", id=42, at_ns=10),
            dict(event="overrun", id=42, at_ns=21, overrun_ns=1),
        ],
    )
    terminal = dict(
        event="overrun",
        id=42,
        at_ns=21,
        occurred_at_ns=21,
        observed_at_ns=250,
        overrun_ns=1,
    )
    log = dict(events=[terminal])
    assert evidence(Mock(spec=Simulation), log, history, 10)["overrun_us"] == 0.001
    with pytest.raises(RuntimeError, match="terminal"):
        evidence(Mock(spec=Simulation), dict(events=[]), history, 10)
