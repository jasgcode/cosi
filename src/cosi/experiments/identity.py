import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from cosi.execution.client import Message


@dataclass(frozen=True, slots=True)
class RunIdentity:
    run_id: str
    plan_id: str | None

    def session(self, assignment: Message) -> str:
        content = dict(run=asdict(self), assignment=assignment)
        encoded = json.dumps(
            content, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        return hashlib.sha256(encoded.encode()).hexdigest()


def load_run(root: Path) -> RunIdentity:
    path = root / "run.json"
    if not path.is_file():
        raise ValueError(
            "Missing run identity. Preserve the original run and start a fresh study."
        )
    data = json.loads(path.read_bytes())
    plan_id = json.loads((root / "manifest.json").read_bytes())["plan_id"]
    if not isinstance(data, dict) or data.get("plan_id") != plan_id:
        raise ValueError("Run identity belongs to another plan")
    run_id = data.get("run_id")
    if (
        not isinstance(run_id, str)
        or len(run_id) != 32
        or any(c not in "0123456789abcdef" for c in run_id)
    ):
        raise ValueError("Invalid run identity")
    return RunIdentity(run_id, plan_id)


def start_run(root: Path) -> RunIdentity:
    path = root / "run.json"
    if path.exists() or any((root / "episodes").glob("*/assignment.json")):
        return load_run(root)
    plan_id = json.loads((root / "manifest.json").read_bytes())["plan_id"]
    identity = RunIdentity(uuid4().hex, plan_id)
    with path.open("x") as output:
        json.dump(asdict(identity), output)
    return identity
