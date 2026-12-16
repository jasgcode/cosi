from dataclasses import replace
from pathlib import Path

import pytest

from cosi.execution.client import Message
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import Journal, Supervisor, read_journal
from cosi.supervisor.replay import Divergence, replay


def test_offline_comparison_detects_first_changed_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "compare.sqlite"
    now = 10
    space = JointSpace("v1", "joint", "arm", ("elbow",), ((-1, 1),), 10)
    cell = Cell(
        ResourceMap("trial", (Interface("joint", "arm", "control"),), {}),
        {"arm": Owned("A", 7)},
    )
    with Journal(path, build="original", clock_domain="scripted") as journal:
        supervisor = Supervisor(
            cell, space, ExecutionLimits(10, 100), clock=lambda: now, journal=journal
        )
        a = supervisor.client("A")
        a.submit("first", JointTarget(space, (0,), 5), expires_ns=30)
        now = 25
        assert supervisor.dispatch(1).message is not None
        supervisor.observe(dict(event="received", id=1, at_ns=25))
        now = 31
        supervisor.observe(dict(event="completed", id=1, at_ns=30))
    history = read_journal(path)
    original = path.read_bytes()

    def forbid(*args: object, **kwargs: object) -> None:
        pytest.fail("Offline replay attempted transport")

    monkeypatch.setattr("subprocess.Popen", forbid)
    result = replay(history)
    assert result.checked == 4 and result.closed
    assert path.read_bytes() == original
    changed: Message = {**history.events[1], "observed_ns": 26}
    later = {**history.events[2], "observed_ns": 26}
    alternative = replace(
        history, events=(history.events[0], changed, later, history.events[3])
    )
    with pytest.raises(Divergence, match="insufficient_time") as failure:
        replay(alternative)
    assert failure.value.sequence == 2
