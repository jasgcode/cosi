from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from cosi.execution.client import Message

from .analysis import summarize
from .episode import EpisodeDefinition
from .identity import load_run, start_run
from .manifest import Condition, Experiment, Scenario, load_plan, plan
from .tracking import BUILTINS, Policy, execute

__all__ = [
    "Condition",
    "Experiment",
    "Policy",
    "Scenario",
    "load_plan",
    "plan",
    "retry",
    "run",
    "summarize",
]


def _bindings(policies: Mapping[str, Policy] | None) -> dict[str, Policy]:
    custom = dict(policies or {})
    if custom.keys() & BUILTINS.keys():
        raise ValueError("Use a unique versioned name for each custom policy")
    return BUILTINS | custom


def run(
    study: Experiment | Path | str | None = None,
    *,
    output: Path | str | None = None,
    policies: Mapping[str, Policy] | None = None,
    binary: Path | None = None,
) -> Message:
    if study is None:
        study = Experiment()
    if isinstance(study, Experiment):
        if output is None:
            runs = Path.cwd() / "cosi-runs"
            runs.mkdir(exist_ok=True)
            output = mkdtemp(prefix="run-", dir=runs)
        root = Path(output)
        exp = plan(root, study)
    else:
        if output is not None:
            raise ValueError("A saved plan already has an output directory")
        root = Path(study)
        exp = load_plan(root)
    folder = root / "episodes"
    folder.mkdir(exist_ok=True)
    bindings = _bindings(policies)
    if any(not (folder / r.episode_id).exists() for r in exp.assignments()):
        required = {exp.policy} | {c.successor for c in exp.conditions if c.successor}
        missing = sorted(name for name in required if not callable(bindings.get(name)))
        if missing:
            raise ValueError(f"Missing policy bindings: {missing}")
        identity = start_run(root)
        for row in exp.assignments():
            path = folder / row.episode_id
            if not path.exists():
                execute(path, exp.episode(row), bindings, binary, identity)
    tmp = root / f".results-{uuid4().hex}.tmp"
    try:
        with tmp.open("x") as stream:
            summary = summarize(root, stream=stream)
        tmp.replace(root / "results.jsonl")
        return summary
    finally:
        tmp.unlink(missing_ok=True)


def retry(
    root: Path | str,
    episode_id: str,
    *,
    policies: Mapping[str, Policy] | None = None,
    binary: Path | None = None,
) -> EpisodeDefinition:
    root = Path(root)
    exp = load_plan(root)
    row = next((row for row in exp.assignments() if row.episode_id == episode_id), None)
    if (
        row is None
        or not (root / "episodes" / episode_id / "assignment.json").is_file()
    ):
        raise ValueError("Unknown attempt")
    original = exp.episode(row)
    new = replace(
        original,
        episode_id=f"retry-{uuid4().hex}",
        parameters=dict(original.parameters, retry_of=episode_id),
    )
    folder = root / "retries"
    folder.mkdir(exist_ok=True)
    execute(folder / new.episode_id, new, _bindings(policies), binary, load_run(root))
    return new
