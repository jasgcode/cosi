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
    for line in sys.stdin:
        try:
            msg = json.loads(line, object_pairs_hook=unique_fields)
            if pack is None and isinstance(msg, dict) and msg.pop("op", None) == "open":
                pack = Pack(Config(**msg))
                response = {"event": "opened"}
            elif pack is not None:
                response = pack.handle(msg)
            else:
                raise ValueError
        except ValueError, TypeError, OverflowError:
            response = {"event": "invalid_message"}
        print(json.dumps(response, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
