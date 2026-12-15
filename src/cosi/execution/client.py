import json
import select
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

type Message = dict[str, Any]
type Exchange = Callable[[Message], Message]


@contextmanager
def executor(
    binary: Path | None = None,
    *,
    realtime: bool = False,
    on_close: Callable[[Message], None] | None = None,
) -> Generator[Exchange]:
    args = [str(binary)] if binary else [sys.executable, "-m", "cosi.execution"]
    if realtime:
        args.append("--realtime")
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as worker:
        writer, reader = worker.stdin, worker.stdout
        assert writer is not None and reader is not None

        def send(message: Message) -> Message:
            writer.write(json.dumps(message, allow_nan=False).encode() + b"\n")
            writer.flush()
            if not select.select([reader], [], [], 5)[0]:
                worker.kill()
                raise TimeoutError("Executor did not respond")
            line = reader.readline()
            if not line:
                raise EOFError("Executor closed before replying")
            return json.loads(line)

        try:
            yield send
        finally:
            writer.close()
            try:
                status = worker.wait(timeout=3)
            except subprocess.TimeoutExpired:
                worker.kill()
                raise
        if status:
            raise subprocess.CalledProcessError(status, args)
        if on_close is not None:
            on_close(json.loads(reader.readline()))
