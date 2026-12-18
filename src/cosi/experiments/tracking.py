from collections.abc import Callable, Mapping
from pathlib import Path

from cosi.execution.client import Exchange, Message, executor
from cosi.execution.protocol import open_session
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.observations import (
    Frame,
    Job,
    Proposal,
    Requirements,
    Snapshot,
    prepare,
)
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import Journal, Supervisor

from .episode import MS, EpisodeDefinition, EpisodeRecorder
from .identity import RunIdentity

type Policy = Callable[[Frame], float]

SPACE = JointSpace("tracking-v1", "joint", "arm", ("elbow",), ((-1, 1),), 5 * MS)
LIMITS = ExecutionLimits(5 * MS, 8 * MS)
BUILTINS: dict[str, Policy] = {
    "half": lambda frame: frame.value / 2,
    "follow": lambda frame: frame.value,
}


def execute(
    directory: Path,
    episode: EpisodeDefinition,
    policies: Mapping[str, Policy],
    binary: Path | None,
    run: RunIdentity,
) -> None:
    if (binary is not None) != (episode.backend == "rust"):
        raise ValueError("Supply a Rust executor binary only for a Rust plan")
    missing = set(episode.policies.values()) - policies.keys()
    if missing:
        raise ValueError(f"Missing policy bindings: {sorted(missing)}")
    recorder = EpisodeRecorder(directory, episode, run=run)
    try:
        with executor(binary) as send:
            reply = send(open_session(recorder.session, 7, SPACE, LIMITS))
            if reply["event"] != "opened":
                recorder.setup_failed(reply["event"])
                return
            with Journal(
                recorder.journal_path,
                build="scripted-reversal-v1",
                clock_domain="scripted",
            ) as journal:
                starts = _track(episode, policies, recorder, send, journal)
    except (OSError, EOFError, TimeoutError) as error:
        if recorder.journal_path.exists():
            raise
        recorder.setup_failed(str(error))
        return
    recorder.finish(episode.horizon_ns, starts)


def _track(
    episode: EpisodeDefinition,
    policies: Mapping[str, Policy],
    recorder: EpisodeRecorder,
    send: Exchange,
    journal: Journal,
) -> list[Message]:
    resources = ResourceMap(
        recorder.session,
        (
            Interface("joint", "arm", "control"),
            Interface("camera", "camera", "observe"),
        ),
        {"camera": frozenset(episode.policies)},
    )
    now = 0
    scene = episode.initial_rad
    params = episode.parameters
    requirements = Requirements(("camera",), params["freshness_ms"] * MS, 0)
    supervisor = Supervisor(
        Cell(resources, {"arm": Owned("A", 7)}, observation_requirements=requirements),
        SPACE,
        LIMITS,
        clock=lambda: now,
        journal=journal,
    )

    def deliver(message: Message) -> str:
        report = send(dict(message, now_ns=now))
        recorder.observe(report, received_ns=now)
        if report["event"] == "retired" and params["drop_confirmation"]:
            return "withheld"
        return supervisor.observe(report)

    def respond(actor: str, sample: int) -> None:
        nonlocal now, scene
        frame = Frame("camera", sample, now, now, episode.reference_rad[now // MS])
        snapshot = Snapshot(
            sample,
            recorder.session,
            actor,
            now,
            (frame,),
            now + requirements.max_age_ns,
        )
        job = prepare(supervisor.cell, snapshot, SPACE, sample)
        if not isinstance(job, Job):
            raise ValueError(f"Cannot prepare observation: {job}")
        prediction = policies[episode.policies[actor]](frame)
        action = JointTarget(SPACE, (prediction,), MS)
        now += MS
        proposal = Proposal(job, frame.captured_ns, now, action)
        answer = supervisor.client(actor).submit_proposal(str(sample), proposal)
        if answer.command_id is None:
            return
        release = supervisor.dispatch(answer.command_id)
        if release.message and deliver(release.message) == "received":
            if deliver({"op": "advance"}) == "started":
                scene = send({"op": "inspect"})["starts"][-1]["positions_rad"][0]
                now += MS
                deliver({"op": "advance"})

    respond("A", 1)
    now = params["reversal_ms"] * MS
    if "B" in episode.policies:
        supervisor.revoke("A", successor="B")
        deliver(supervisor.retirement_request())
        now += params["delay_ms"] * MS
        if supervisor.client("B").request_control("takeover").outcome == "granted":
            respond("B", 2)
    else:
        respond("A", 2)
    end = episode.horizon_ns
    recorder.capture_final(Frame("joint", 1, end, end, scene))
    return send({"op": "inspect"})["starts"]
