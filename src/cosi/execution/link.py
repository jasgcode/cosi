import json
import socket
from dataclasses import dataclass

from cosi.execution.client import Message


@dataclass(frozen=True, slots=True)
class Link:
    path: str

    def exchange(self, msg: Message) -> Message:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(1)
            sock.connect(self.path)
            sock.sendall(json.dumps(msg, allow_nan=False).encode() + b"\n")
            with sock.makefile("rb") as reader:
                response = json.loads(reader.readline())
        if not isinstance(response, dict) or not (
            {"event", "starts"} & response.keys()
        ):
            raise ValueError("Invalid controller response")
        return response
