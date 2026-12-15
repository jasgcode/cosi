import argparse
import json
import sys

from cosi.execution.link import Link
from cosi.execution.pack import Config, Pack


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def main() -> None:
    pack = None
    live = None
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--realtime", action="store_true")
    parser.add_argument("--controller")
    parser.add_argument("--persistent", action="store_true")
    parser.add_argument("--metrics", action="store_true")
    parser.add_argument("--async-ipc", action="store_true")
    parser.add_argument("--exchange-us", type=int, default=1_000_000)
    args = parser.parse_args()
    if args.async_ipc and not args.persistent:
        parser.error("--async-ipc requires --persistent")
    if (
        (args.controller and not args.realtime)
        or (
            not args.controller
            and (args.persistent or args.metrics or args.exchange_us != 1_000_000)
        )
        or not 1 <= args.exchange_us <= 1_000_000
    ):
        parser.error(
            "Controller options require --realtime --controller PATH and a 1–1000000 µs budget"
        )
    link = (
        Link(
            args.controller,
            persistent=args.persistent,
            exchange_us=args.exchange_us,
            metrics=args.metrics,
        )
        if args.controller
        else None
    )
    try:
        for line in sys.stdin:
            try:
                msg = json.loads(line, object_pairs_hook=unique_fields)
                if (
                    pack is None
                    and isinstance(msg, dict)
                    and msg.pop("op", None) == "open"
                ):
                    config = Config(**msg)
                    if link:
                        try:
                            bound = link.exchange(
                                dict(op="bind", config=msg, persistent=link.persistent)
                            )
                        except OSError, ValueError:
                            bound = {}
                        if bound != dict(event="bound", independent_timeout=True):
                            link.close()
                            print(
                                json.dumps(dict(event="unsupported_controller")),
                                flush=True,
                            )
                            continue
                    pack = Pack(config, external=link is not None)
                    if args.realtime:
                        from cosi.execution.realtime import Realtime

                        live = Realtime(pack, link, async_ipc=args.async_ipc)
                    response = {"event": "opened"}
                elif live is not None and isinstance(msg, dict):
                    response = live.exchange(msg)
                elif pack is not None:
                    response = pack.handle(msg)
                else:
                    raise ValueError
            except ValueError, TypeError, OverflowError:
                response = {"event": "invalid_message"}
            print(json.dumps(response, allow_nan=False), flush=True)
    finally:
        summary = live.close() if live is not None else None
        if link:
            link.close()
    if summary is not None:
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
