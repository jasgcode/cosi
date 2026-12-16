import hashlib
import json
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, fields
from itertools import combinations, zip_longest
from math import isfinite
from pathlib import Path

from cosi.execution.client import Message
from cosi.experiments.episode import MS, EpisodeDefinition

VERSION = 1
DEFAULTS: Message = {"duration_ms": 10}
VARY = {"successor", "delay_ms", "freshness_ms", "drop_confirmation"}


@dataclass(frozen=True, slots=True)
class Condition:
    name: str
    successor: str | None = None
    delay_ms: int = 0
    freshness_ms: int = 8
    drop_confirmation: bool = False


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    amplitude_rad: float = 0.5
    reversal_ms: int = 4


@dataclass(frozen=True, slots=True)
class Assignment:
    episode_id: str
    pair_id: str
    scenario: str
    condition: str


def _unique(items: tuple[Condition, ...] | tuple[Scenario, ...], label: str) -> None:
    if not items or len({i.name for i in items}) != len(items):
        raise ValueError(f"{label} must have unique names")
    if any(not isinstance(i.name, str) or not i.name.strip() for i in items):
        raise ValueError(f"Invalid {label} name")


@dataclass(frozen=True, slots=True)
class Experiment:
    name: str = "tracking"
    conditions: tuple[Condition, ...] = (Condition("stay"),)
    scenarios: tuple[Scenario, ...] = (Scenario("reversal"),)
    vary: tuple[str, ...] = ()
    policy: str = "half"
    repetitions: int = 1
    seed: int = 0
    backend: str = "python"
    duration_ms: int = DEFAULTS["duration_ms"]
    initial_rad: float = 0.0
    tolerance_rad: float = 0.01
    scorer: str = "mock-setpoint-v1"
    task: str = "scripted-reversal-v1"

    def __post_init__(self) -> None:
        for key in ("conditions", "scenarios", "vary"):
            object.__setattr__(self, key, tuple(getattr(self, key)))
        _unique(self.conditions, "conditions")
        _unique(self.scenarios, "scenarios")
        labels = {f"{b.name}-{a.name}" for a, b in combinations(self.conditions, 2)}
        n = len(self.conditions)
        if len(labels) != n * (n - 1) // 2:
            raise ValueError("Ambiguous comparison labels. Rename a condition.")
        if self.scorer != "mock-setpoint-v1":
            raise ValueError("Unsupported scorer")
        if self.task != "scripted-reversal-v1" or self.backend not in (
            "python",
            "rust",
        ):
            raise ValueError("Unsupported task or backend")
        if not all(isinstance(v, str) and v.strip() for v in (self.name, self.policy)):
            raise ValueError("Invalid name or policy")
        if (
            type(self.seed) is not int
            or type(self.repetitions) is not int
            or self.repetitions < 1
        ):
            raise ValueError("Expected integer seed and positive repetitions")
        if type(self.duration_ms) is not int or self.duration_ms < 5:
            raise ValueError("Invalid duration_ms")
        if set(self.vary) - VARY or len(set(self.vary)) != len(self.vary):
            raise ValueError("Invalid vary fields")
        for key in sorted(VARY.difference(self.vary)):
            if any(
                getattr(c, key) != getattr(self.conditions[0], key)
                for c in self.conditions
            ):
                raise ValueError(f"Undeclared difference in {key}")
        for c in self.conditions:
            if c.successor is not None and (
                not isinstance(c.successor, str) or not c.successor.strip()
            ):
                raise ValueError("Invalid successor")
            if type(c.drop_confirmation) is not bool or (
                not c.successor and (c.delay_ms or c.drop_confirmation)
            ):
                raise ValueError("A delayed or lost transfer requires a successor")
            if (
                type(c.delay_ms) is not int
                or c.delay_ms < 0
                or type(c.freshness_ms) is not int
                or c.freshness_ms < 1
            ):
                raise ValueError("Invalid delay_ms or freshness_ms")
        angles = (
            self.initial_rad,
            self.tolerance_rad,
            *(s.amplitude_rad for s in self.scenarios),
        )
        if (
            not all(type(x) in (float, int) and isfinite(x) for x in angles)
            or self.tolerance_rad < 0
            or any(
                abs(x) > 1
                for x in (self.initial_rad, *(s.amplitude_rad for s in self.scenarios))
            )
        ):
            raise ValueError("Invalid angles or tolerance")
        delay = max(c.delay_ms for c in self.conditions)
        for s in self.scenarios:
            if (
                type(s.reversal_ms) is not int
                or not 2 < s.reversal_ms <= self.duration_ms - delay - 2
            ):
                raise ValueError("Reversal and delayed hold must fit duration_ms")

    @property
    def count(self) -> int:
        return self.repetitions * len(self.conditions) * len(self.scenarios)

    def assignments(self) -> Iterator[Assignment]:
        order = 0
        for repeat in range(self.repetitions):
            for index, scenario in enumerate(self.scenarios):
                group = repeat * len(self.scenarios) + index
                offset = (self.seed + group) % len(self.conditions)
                for c in self.conditions[offset:] + self.conditions[:offset]:
                    order += 1
                    yield Assignment(
                        f"ep-{order:08}", f"group-{group + 1:08}", scenario.name, c.name
                    )

    def validate(self, rows: Iterable[Assignment]) -> None:
        for actual, expected in zip_longest(rows, self.assignments()):
            if actual != expected:
                if actual and expected and actual.episode_id != expected.episode_id:
                    raise ValueError("Unexpected episode_id in assignment order")
                raise ValueError("Missing or inconsistent assignment")

    def episode(self, row: Assignment) -> EpisodeDefinition:
        s = next(x for x in self.scenarios if x.name == row.scenario)
        c = next(x for x in self.conditions if x.name == row.condition)
        policies = {"A": self.policy}
        if c.successor:
            policies["B"] = c.successor
        return EpisodeDefinition(
            episode_id=row.episode_id,
            pair_id=row.pair_id,
            condition=c.name,
            backend=self.backend,
            policies=policies,
            parameters=dict(
                scenario=s.name,
                reversal_ms=s.reversal_ms,
                delay_ms=c.delay_ms,
                freshness_ms=c.freshness_ms,
                drop_confirmation=c.drop_confirmation,
            ),
            reference_rad=(s.amplitude_rad,) * s.reversal_ms
            + (-s.amplitude_rad,) * (self.duration_ms - s.reversal_ms),
            initial_rad=self.initial_rad,
            tolerance_rad=self.tolerance_rad,
            cutoff_ns=(self.duration_ms + 2) * MS,
            scorer=self.scorer,
        )

    @classmethod
    def from_dict(cls, config: Message, *, frozen: bool = False) -> Experiment:
        if frozen and set(config) != {f.name for f in fields(cls)}:
            raise ValueError("Incomplete frozen experiment")
        data: Message = dict(config) if frozen else DEFAULTS | config
        for key, kind in (("conditions", Condition), ("scenarios", Scenario)):
            if key in data:
                if frozen and any(
                    set(item) != {f.name for f in fields(kind)} for item in data[key]
                ):
                    raise ValueError(f"Incomplete frozen {key}")
                data[key] = tuple(kind(**item) for item in data[key])
        return cls(**data)


def _encode(data: Message) -> bytes:
    return (
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def _manifest(exp: Experiment, digest: str) -> Message:
    data = dict(
        version=VERSION,
        experiment=asdict(exp),
        assignments="assignments.jsonl",
        clock="scripted",
        sample_period_ns=MS,
        inference_ns=MS,
        hold_ns=MS,
        evidence_grace_ns=2 * MS,
        primary_metric="tracking_mae_rad",
        comparison="paired_complete_cases",
        recording="sqlite-strict",
        count=exp.count,
        sha256=digest,
    )
    return dict(data, plan_id=hashlib.sha256(_encode(data)).hexdigest())


def plan(root: Path | str, config: Experiment | Message) -> Experiment:
    root = Path(root)
    exp = config if isinstance(config, Experiment) else Experiment.from_dict(config)
    if (root / "manifest.json").exists():
        if exp != load_plan(root):
            raise ValueError("Run directory already has a different plan")
        return exp
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Expected an empty run directory")
    digest = hashlib.sha256()
    with (root / "assignments.jsonl").open("xb") as stream:
        for row in exp.assignments():
            line = _encode(asdict(row))
            stream.write(line)
            digest.update(line)
    with (root / "manifest.json").open("xb") as file:
        file.write(_encode(_manifest(exp, digest.hexdigest())))
    return exp


def load_plan(root: Path | str) -> Experiment:
    root = Path(root)
    data = json.loads((root / "manifest.json").read_bytes())
    if data["version"] != VERSION:
        raise ValueError("Unsupported manifest version")
    exp = Experiment.from_dict(data["experiment"], frozen=True)
    digest = hashlib.sha256()

    def rows() -> Iterator[Assignment]:
        with (root / "assignments.jsonl").open("rb") as stream:
            for line in stream:
                digest.update(line)
                try:
                    yield Assignment(**json.loads(line))
                except (TypeError, ValueError) as error:
                    raise ValueError("Invalid assignment") from error

    exp.validate(rows())
    if _encode(data) != _encode(_manifest(exp, digest.hexdigest())):
        raise ValueError("Manifest or assignment digest mismatch")
    return exp
