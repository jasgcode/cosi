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
    link = None
    if len(sys.argv) == 4 and sys.argv[1:3] == ["--realtime", "--controller"]:
        link = Link(sys.argv[3])
    elif sys.argv[1:] not in ([], ["--realtime"]):
        raise SystemExit(
            "usage: python -m cosi.execution [--realtime [--controller PATH]]"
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
                            bound = link.exchange(dict(op="bind", config=msg))
                        except OSError, ValueError:
                            bound = {}
                        if bound != dict(event="bound", independent_timeout=True):
                            print(
                                json.dumps(dict(event="unsupported_controller")),
                                flush=True,
                            )
                            continue
                    pack = Pack(config, external=link is not None)
                    if sys.argv[1:]:
                        from cosi.execution.realtime import Realtime

                        live = Realtime(pack, link)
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
    if summary is not None:
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
