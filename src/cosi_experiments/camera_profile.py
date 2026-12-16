import json
import subprocess
import sys
from pathlib import Path
from tempfile import mkdtemp

from cosi_experiments.camera_stress import CONFIGS

PAIRS = 512


def main() -> None:
    root = Path("target/profiles")
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="camera-", dir=root))
    print(f"Camera reports in {directory}", flush=True)
    expected = None
    for engine, mode in CONFIGS:
        name = f"{engine}-{mode}"
        args = ["--worker", engine, mode, "--scene", "pair", "--count", str(PAIRS)]
        script = "src/cosi_experiments/camera_stress.py"
        cpu = directory / f"{name}.json"
        calls = directory / f"{name}.out"
        runs = {
            "baseline": [sys.executable, script, *args],
            "scalene": [
                "scalene",
                "run",
                "--cpu-only",
                "--cpu-sampling-rate",
                "0.001",
                "-o",
                str(cpu),
                script,
                "---",
                *args,
            ],
        }
        if engine == "rust":
            runs["callgrind"] = [
                "valgrind",
                "--tool=callgrind",
                "--collect-atstart=no",
                "--toggle-collect=*cosi_camera*::__pymethod_*",
                f"--callgrind-out-file={calls}",
                sys.executable,
                script,
                *args,
            ]
        for label, command in runs.items():
            data = subprocess.check_output(command)
            row = json.loads(data)
            key = (row["digest"], row["verified"], row["capture_bytes"])
            if expected is None:
                expected = key
            if (
                key != expected
                or row["verified"] != PAIRS * 2
                or row["copy_bytes"] != (row["capture_bytes"] if mode == "copy" else 0)
            ):
                raise RuntimeError("Replay disagreement", name, label)
            (directory / f"{name}-{label}.json").write_bytes(data)
            print(f"{name} {label} verified {row['verified']} images", flush=True)
        with (directory / f"{name}.txt").open("w") as output:
            subprocess.run(
                ["scalene", "view", "--cli", str(cpu)], stdout=output, check=True
            )
        if engine == "rust":
            report = directory / f"{name}-calls.txt"
            with report.open("w") as output:
                subprocess.run(
                    ["callgrind_annotate", "--auto=no", "--inclusive=yes", str(calls)],
                    stdout=output,
                    check=True,
                )
            if "__pymethod_write__" not in report.read_text():
                raise RuntimeError("Missing Rust symbols in Callgrind profile")


if __name__ == "__main__":
    main()
