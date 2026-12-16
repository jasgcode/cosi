import json
from dataclasses import replace
from pathlib import Path

import pytest

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import open_session
from cosi.kernel.actions import JointTarget
from cosi.kernel.observations import Frame, Job, Proposal, Snapshot, prepare
from cosi.kernel.resources import Cell, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import Journal, Supervisor
from cosi.supervisor.replay import replay
from cosi_experiments.episode import (
    EpisodeDefinition,
    EpisodeRecorder,
    read_episode,
    score,
)
from cosi_experiments.shared import MS, SPACE
from cosi_experiments.stream_setup import CELL, LIMITS

FIXTURES = json.loads(
    (Path(__file__).parents[1] / "fixtures/episodes.json").read_text()
)


@pytest.mark.parametrize("backend", ["python", "rust"])
@pytest.mark.parametrize("case", FIXTURES["cases"], ids=lambda x: x["id"])
def test_episode(case: Message, backend: str, binary: Path, tmp_path: Path) -> None:
    root = tmp_path / case["id"]
    definition = EpisodeDefinition(
        episode_id=f"{backend}-{case['id']}",
        pair_id="reversal-1",
        policies={
            "A": "script-v1",
            **({"B": "script-v1"} if "switch_ms" in case else {}),
        },
        parameters={k: v for k, v in case.items() if k not in ("id", "expect")},
        condition=case["id"],
        backend=backend,
        reference_rad=tuple(FIXTURES["target_rad"]),
        initial_rad=0.0,
        tolerance_rad=0.01,
        cutoff_ns=12 * MS,
    )
    recorder = EpisodeRecorder(root, definition)
    assert (root / "assignment.json").is_file()
    with executor(binary if backend == "rust" else None) as send:
        setup = open_session(definition.episode_id, 7, SPACE, LIMITS)
        if case.get("invalid_setup"):
            setup["max_hold_ns"] = 0
        opened = send(setup)
        if opened["event"] != "opened":
            assert case.get("invalid_setup") and opened["event"] == "invalid_message"
            recorder.setup_failed(opened["event"])
        else:
            drive(case, definition, recorder, send)

    record = read_episode(root)
    assert record.definition == definition
    expected = case["expect"]
    result = score(record)
    assert result.termination == expected.get("termination", "horizon")
    assert result.task == expected["task"]
    assert result.handoff == expected["handoff"]
    assert result.tracking_gap == expected.get("gap")
    assert result.start_ids == tuple(expected["starts"])
    assert result.deadline_misses == expected.get("deadline_misses", 0)
    if expected["mae"] is None:
        assert result.tracking_mae_rad is None
    else:
        assert result.tracking_mae_rad == pytest.approx(expected["mae"])
    assert score(read_episode(root)) == result
    if case.get("invalid_setup"):
        assert record.history is None and record.reason == "invalid_message"
        return
    history = record.history
    assert history is not None and replay(history).checked == len(history.events)
    if "wait_ms" in expected:
        assert result.handoff_to_start_ns == expected["wait_ms"] * MS
    if "event" in expected:
        assert expected["event"] in [row["outcome"] for row in history.events]
    if case.get("drop") == "retired":
        assert all(row["operation"] != "retired" for row in history.events)
        assert any(row["event"] == "retired" for row in record.observer)
    if "execution" in expected:
        assert history.status("A", "first").execution == expected["execution"]
    if case.get("first_age_limit_ms"):
        first = history.events[0]
        assert first["operation"] == "proposal" and first["command"] is None
        assert first["input"]["action"]["positions_rad"][0] == 0.5
    if "observed_ms" in expected:
        late = history.events[-1]
        assert late["reported_ns"] == expected["reported_ms"] * MS
        assert late["observed_ns"] == expected["observed_ms"] * MS
        assert late["command_id"] == 1 and record.end_ns == 10 * MS
    if "reset_rad" in case:
        assert record.final is not None and record.final.value == -0.5
    if case["id"] == "single_agent":
        assert result.input_ages_ns == (MS, MS)
    if case["id"] == "offline_rescore":
        missing = score(replace(record, starts=None))
        assert (
            missing.tracking_gap == "start_history_missing"
            and missing.task == "success"
        )
        late_observer = tuple(
            dict(event, received_ns=definition.cutoff_ns + 1)
            if event["event"] == "started"
            else event
            for event in record.observer
        )
        assert score(replace(record, observer=late_observer)).tracking_mae_rad is None
        assert record.starts
        foreign = dict(record.starts[0], session="another-episode")
        with pytest.raises(ValueError, match="start"):
            score(replace(record, starts=(foreign, *record.starts[1:])))
    if case.get("interrupt_ms"):
        assert record.end_ns == case["interrupt_ms"] * MS


def drive(
    case: Message,
    definition: EpisodeDefinition,
    recorder: EpisodeRecorder,
    send: Exchange,
) -> None:
    resources = ResourceMap(
        definition.episode_id,
        tuple(CELL.resources.by_name.values()),
        {"camera": frozenset(("A", "B"))},
    )
    now = 0
    delayed: list[Message] = []
    scene = definition.initial_rad
    drop = case.get("drop")

    def propose(
        actor: str, name: str, position: float, age_ms: int = 8
    ) -> Message | None:
        capture = now - MS if actor == "A" else now
        frame = Frame(
            "camera",
            now // MS,
            capture,
            capture,
            definition.reference_rad[capture // MS],
        )
        snapshot = Snapshot(
            frame.sequence,
            resources.session,
            actor,
            capture,
            (frame,),
            frame.captured_ns + age_ms * MS,
        )
        job = prepare(supervisor.cell, snapshot, SPACE, frame.sequence)
        assert isinstance(job, Job)
        action = JointTarget(SPACE, (position, 0, 0), MS)
        proposal = Proposal(job, capture, now, action)
        reply = supervisor.client(actor).submit_proposal(name, proposal)
        if reply.command_id is None:
            assert reply.outcome == "stale"
            return None
        return supervisor.dispatch(reply.command_id).message

    def deliver(message: Message) -> None:
        nonlocal scene
        report = send(dict(message, now_ns=now))
        event = report["event"]
        if event == "started":
            scene = send({"op": "inspect"})["starts"][-1]["positions_rad"][0]
        if not (drop == "observer_start" and event == "started" and report["id"] == 1):
            recorder.observe(report, received_ns=now)
        if event == drop or (drop == "execution" and event in ("started", "completed")):
            return
        if event == "completed" and report["id"] == 1 and "delay_report_ms" in case:
            delayed.append(report)
            return
        supervisor.observe(report)

    def apply(message: Message) -> None:
        nonlocal now
        deliver(message)
        if case.get("duplicate"):
            deliver(message)
        deliver({"op": "advance"})
        now += MS
        deliver({"op": "advance"})

    with Journal(
        recorder.journal_path, build="episode-test", clock_domain="scripted"
    ) as journal:
        supervisor = Supervisor(
            Cell(resources, {"arm": Owned("A", 7)}),
            SPACE,
            LIMITS,
            clock=lambda: now,
            journal=journal,
        )
        if not case.get("idle"):
            now = MS
            first = propose("A", "first", 0.5, case.get("first_age_limit_ms", 8))
            if first is not None:
                apply(first)
            pending = propose("A", "late", 0.25) if case.get("in_flight") else None
            actor = "A"
            now = 3 * MS
            if "switch_ms" in case:
                assert supervisor.revoke("A", successor="B") == "revoked"
                deliver(supervisor.retirement_request())
                actor = "B"
            now = case.get("interrupt_ms", case.get("switch_ms", 4)) * MS
            if pending is not None:
                deliver(pending)
            if "interrupt_ms" not in case and (
                actor == "A"
                or supervisor.client("B").request_control("g1").outcome == "granted"
            ):
                second = propose(actor, "second", -0.5)
                assert second is not None
                apply(second)

        end = case.get("interrupt_ms", len(definition.reference_rad)) * MS
        starts = send({"op": "inspect"})["starts"]
        if drop != "final" and "interrupt_ms" not in case:
            recorder.capture_final(Frame("joint", 1, end, end, scene))
        if "reset_rad" in case:
            scene = case["reset_rad"]
            recorder.capture_final(Frame("joint", 2, end + MS, end + MS, scene))
        for report in delayed:
            now = report["at_ns"] + case["delay_report_ms"] * MS
            supervisor.observe(report)
    recorder.finish(
        end, starts, reason="intervention" if "interrupt_ms" in case else None
    )
