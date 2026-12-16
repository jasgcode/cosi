import argparse
import json
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from cosi.execution.client import Message
from cosi_experiments.durable import trial
from cosi_experiments.storage_load import INTENSITIES, LOADS, Load, LoadError

MODES = ("memory", "strict", "grouped")


def measure(
    folder: Path,
    binary: Path | None,
    mode: str,
    name: str,
    intensity: str,
    hz: int,
    count: int,
    *,
    samples: bool = False,
    offset_us: int = 0,
) -> Message:
    if (
        mode not in MODES
        or not 1 <= hz <= 1000
        or not 1 <= count <= min(100_000, 1800 * hz)
    ):
        raise ValueError(
            "Use 1–1000 Hz, at most 100,000 commands and at most 30 minutes"
        )
    if not 0 <= offset_us <= 1_000_000:
        raise ValueError("Use a start offset between 0 and 1,000,000 microseconds")
    load = Load(folder, name, intensity, 20 + count // hz)
    path = folder / "trial.sqlite" if mode != "memory" else None
    result = trial(
        binary,
        path,
        hz=hz,
        count=count,
        grouped=mode == "grouped",
        load=load,
        samples=samples,
        offset_us=offset_us,
    )
    return dict(**result, load=name, intensity=intensity, load_metrics=load.metrics)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hz", type=int, default=100)
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--offset-us", type=int, nargs="+", default=[0])
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--load", choices=LOADS, nargs="+")
    parser.add_argument("--mode", choices=MODES, nargs="+")
    parser.add_argument("--backend", choices=("python", "rust"), nargs="+")
    parser.add_argument(
        "--intensity", choices=INTENSITIES, nargs="+", default=["moderate"]
    )
    parser.add_argument("--samples", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("Use at least one repetition")
    modes = args.mode or (MODES if args.matrix else ("grouped",))
    loads = args.load or (LOADS if args.matrix else ("idle",))
    backends = args.backend or ("python", "rust")
    configs = list(product(args.intensity, loads, backends, modes, args.offset_us))
    for repeat in range(1, args.repeats + 1):
        for intensity, name, backend, mode, offset in configs:
            binary = Path("target/release/cosi-executor") if backend == "rust" else None
            with TemporaryDirectory(dir="target") as folder:
                try:
                    result = measure(
                        Path(folder),
                        binary,
                        mode,
                        name,
                        intensity,
                        args.hz,
                        args.count,
                        samples=args.samples,
                        offset_us=offset,
                    )
                except (LoadError, ValueError) as exc:
                    parser.exit(1, f"Invalid {name} trial: {exc}\n")
            print(json.dumps(dict(repeat=repeat, **result)), flush=True)
        configs.reverse()


if __name__ == "__main__":
    main()
