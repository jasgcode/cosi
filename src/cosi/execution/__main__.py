import json
import sys

from cosi.execution.pack import Config, Pack


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def main() -> None:
    pack = None
    live = None
    if sys.argv[1:] not in ([], ["--realtime"]):
        raise SystemExit("usage: python -m cosi.execution [--realtime]")
    try:
        for line in sys.stdin:
            try:
                msg = json.loads(line, object_pairs_hook=unique_fields)
                if (
                    pack is None
                    and isinstance(msg, dict)
                    and msg.pop("op", None) == "open"
                ):
                    pack = Pack(Config(**msg))
                    if sys.argv[1:]:
                        from cosi.execution.realtime import Realtime

                        live = Realtime(pack)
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
