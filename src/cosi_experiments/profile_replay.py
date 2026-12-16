import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from tempfile import mkdtemp

from cosi.execution.client import Message
from cosi.execution.protocol import encode
from cosi.kernel.actions import JointTarget
from cosi.kernel.authorization import AuthorizedCommand, authorize
from cosi_experiments.shared import MS, SPACE
from cosi_experiments.stream_setup import CELL, LIMITS, SESSION, target

COMMANDS = 19_999


def workload(count: int) -> Iterator[tuple[Message, Message]]:
    yield SESSION, dict(event="opened")
    for key in range(1, count + 1):
        issued = 2 * key * MS
        position = target(issued - 2 * MS + 217 * MS)
        command = authorize(
            CELL,
            "A",
            JointTarget(SPACE, (position, 0, 0), MS),
            SPACE,
            LIMITS,
            command_id=key,
            now_ns=issued,
            expires_ns=issued + LIMITS.max_authorization_horizon_ns,
        )
        if not isinstance(command, AuthorizedCommand):
            raise ValueError(command)
        yield (
            dict(op="receive", command=encode(command), now_ns=issued),
            dict(event="received", id=key, at_ns=issued),
        )
        for offset, event in [(MS, "started"), (2 * MS, "completed")]:
            at = issued + offset
            yield dict(op="advance", now_ns=at), dict(event=event, id=key, at_ns=at)


def check_replies(path: Path, count: int) -> None:
    with path.open() as replies:
        pairs = zip(replies, workload(count), strict=True)
        for index, (line, (_, expected)) in enumerate(pairs, 1):
            if json.loads(line) != expected:
                raise ValueError(
                    f"{path} reply {index} expected {expected}, got {line}"
                )


def main() -> None:
    root = Path("target/profiles")
    root.mkdir(parents=True, exist_ok=True)
    results = Path(mkdtemp(dir=root))
    trace = results / "requests.jsonl"
    with trace.open("w") as output:
        for request, _ in workload(COMMANDS):
            print(json.dumps(request, allow_nan=False), file=output)
    rust = Path(os.environ.get("CARGO_TARGET_DIR", "target")) / "release/cosi-executor"
    python_report = results / "scalene.json"
    rust_report = results / "callgrind.out"
    runs = {
        "python": [sys.executable, "-m", "cosi.execution"],
        "rust": [str(rust)],
        "scalene": [
            "scalene",
            "run",
            "--cpu-only",
            "--cpu-sampling-rate",
            "0.001",
            "-o",
            str(python_report),
            "src/cosi/execution/__main__.py",
        ],
        "callgrind": [
            "valgrind",
            "--tool=callgrind",
            f"--callgrind-out-file={rust_report}",
            str(rust),
        ],
    }
    for name, args in runs.items():
        path = results / f"{name}.jsonl"
        with trace.open() as source, path.open("w") as replies:
            subprocess.run(args, stdin=source, stdout=replies, check=True)
        check_replies(path, COMMANDS)
        print(f"{name} matched {1 + 3 * COMMANDS:,} expected replies", flush=True)
    for name, args in [
        ("scalene", ["scalene", "view", "--cli", str(python_report)]),
        ("callgrind", ["callgrind_annotate", "--auto=no", str(rust_report)]),
    ]:
        with (results / f"{name}.txt").open("w") as report:
            subprocess.run(args, stdout=report, check=True)
    print(f"Reports and replay files saved in {results}")


if __name__ == "__main__":
    main()
