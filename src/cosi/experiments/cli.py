import argparse
import json
import sys
from pathlib import Path
from typing import Never

from cosi.execution.client import Message

from . import Experiment, plan, run, summarize


def _read(path: Path) -> Experiment:
    text = sys.stdin.read() if str(path) == "-" else path.read_text()
    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as e:
            raise ValueError("Install cosi[yaml] to read YAML files") from e
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ValueError(str(e)) from e
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Expected an experiment object")
    return Experiment.from_dict(data)


def _invoke(args: argparse.Namespace) -> Message:
    if args.action == "plan":
        exp = plan(args.out, _read(args.source))
        info = json.loads((args.out / "manifest.json").read_bytes())
        return dict(
            name=exp.name,
            plan_id=info["plan_id"],
            planned=exp.count,
            directory=str(args.out),
            backend=exp.backend,
            vary=exp.vary,
        )
    if args.action == "summarize":
        return summarize(args.source)
    if args.source is None:
        return run(output=args.out, binary=args.binary)
    if args.source.is_dir():
        return run(args.source, output=args.out, binary=args.binary)
    return run(_read(args.source), output=args.out, binary=args.binary)


class CommandParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        if self.prog.startswith("cosi agent"):
            print(json.dumps(dict(version=1, ok=False, error=message)))
            raise SystemExit(2)
        super().error(message)


def main() -> None:
    argv = sys.argv[1:]
    agent = argv[:1] == ["agent"]
    parser = CommandParser(
        prog="cosi agent" if agent else "cosi",
        description="Scripted tracking experiments. Prefix commands with 'agent' for JSON.",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    preview = commands.add_parser(
        "plan", help="Freeze a JSON or YAML definition without executing it"
    )
    preview.add_argument(
        "source", type=Path, help="Definition file or - for JSON on stdin"
    )
    preview.add_argument("--out", type=Path, required=True)
    launch = commands.add_parser(
        "run", help="Run the default mock, a definition or a saved plan"
    )
    launch.add_argument("source", type=Path, nargs="?")
    launch.add_argument("--out", type=Path)
    launch.add_argument("--binary", type=Path, help="Rust executor for a Rust plan")
    summary = commands.add_parser("summarize", help="Recompute comparisons offline")
    summary.add_argument("source", type=Path)
    args = parser.parse_args(argv[1:] if agent else argv)
    try:
        result = _invoke(args)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        if agent:
            print(json.dumps(dict(version=1, ok=False, error=str(error))))
        else:
            print(f"Cannot {args.action} experiment. {error}", file=sys.stderr)
        raise SystemExit(1) from error
    if agent:
        print(json.dumps(dict(version=1, ok=True, **result), allow_nan=False))
    elif args.action == "plan":
        print(f"{result['name']} · {result['planned']} episodes · {result['backend']}")
        print(f"Plan {result['plan_id']} saved in {result['directory']}")
    else:
        print(f"{result['scored']}/{result['planned']} scored · {result['directory']}")
        for name, row in result["conditions"].items():
            value = row["mae_rad"]
            error = "unknown" if value is None else f"{value:.5g} rad"
            print(f"  {name}  {row['scored']}/{row['planned']}  mean error {error}")
        for key, row in result["comparisons"].items():
            diff = row["delta_rad"]
            delta = "unknown" if diff is None else f"{diff:+.5g} rad"
            print(f"  {key}  {row['pairs']} pairs  difference {delta}")
