import json
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import combinations, groupby
from pathlib import Path
from typing import TextIO

from cosi.execution.client import Message

from .episode import read_episode, score
from .identity import RunIdentity, load_run
from .manifest import Assignment, Experiment, load_plan


def _attempt(
    root: Path, experiment: Experiment, row: Assignment, run: RunIdentity | None
) -> Message:
    directory = root / "episodes" / row.episode_id
    if not directory.exists():
        return {"termination": "unstarted"}
    if not (directory / "evidence.json").is_file():
        return {"termination": "incomplete"}
    record = read_episode(directory, run=run)
    if record.definition != experiment.episode(row):
        raise ValueError(f"Episode differs from plan: {row.episode_id}")
    return dict(
        asdict(score(record)),
        reason=record.reason,
        elapsed_wall_ns=record.elapsed_wall_ns,
    )


def summarize(root: Path | str, *, stream: TextIO | None = None) -> Message:
    root = Path(root)
    experiment = load_plan(root)
    run = load_run(root) if (root / "run.json").exists() else None
    names = [c.name for c in experiment.conditions]
    counts: Counter[str] = Counter()
    stats = {name: Counter() for name in names}
    errors: defaultdict[str, float] = defaultdict(float)
    pairs: Counter[str] = Counter()
    deltas: defaultdict[str, float] = defaultdict(float)
    comparisons = list(combinations(names, 2))
    for _, group in groupby(experiment.assignments(), key=lambda r: r.pair_id):
        matched: dict[str, float] = {}
        for row in group:
            evidence = _attempt(root, experiment, row, run)
            if stream:
                print(json.dumps(asdict(row) | evidence, allow_nan=False), file=stream)
            name = row.condition
            state = evidence["termination"]
            counts[state] += 1
            stats[name]["planned"] += 1
            stats[name][state] += 1
            if evidence.get("tracking_gap"):
                stats[name]["unscorable"] += 1
            if evidence.get("handoff") == "blocked":
                stats[name]["blocked"] += 1
            value = evidence.get("tracking_mae_rad")
            if value is not None:
                matched[name] = value
                errors[name] += value
                stats[name]["scored"] += 1
        for baseline, variant in comparisons:
            if baseline in matched and variant in matched:
                key = f"{variant}-{baseline}"
                pairs[key] += 1
                deltas[key] += matched[variant] - matched[baseline]

    conditions = {}
    for name, c in stats.items():
        n = c["scored"]
        conditions[name] = dict(c, scored=n, mae_rad=errors[name] / n if n else None)
    contrasts = {}
    for baseline, variant in comparisons:
        key = f"{variant}-{baseline}"
        n = pairs[key]
        contrasts[key] = dict(pairs=n, delta_rad=deltas[key] / n if n else None)
    return dict(
        directory=str(root),
        planned=experiment.count,
        counts=dict(counts),
        scored=sum(c["scored"] for c in stats.values()),
        retries=sum(1 for _ in (root / "retries").glob("*/assignment.json")),
        conditions=conditions,
        comparisons=contrasts,
    )
