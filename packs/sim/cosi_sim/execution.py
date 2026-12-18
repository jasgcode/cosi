import json
import socket
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from cosi.execution.client import Exchange, Message
from cosi.execution.pack import Config, Pack, number
from cosi.execution.protocol import open_session
from cosi.kernel.actions import JointSpace
from cosi.kernel.authorization import ExecutionLimits, uint


@contextmanager
def worker(
    scene: Path, *, python: Path = Path(sys.executable), keyframe: str = "home"
) -> Generator[Exchange]:
    args = [python, "-I", Path(__file__).with_name("plant.py"), scene, keyframe]
    parent, child = socket.socketpair()
    with (
        parent,
        child,
        subprocess.Popen(args, stdin=child.fileno(), stdout=child.fileno()) as proc,
    ):
        child.close()
        parent.settimeout(10)
        with parent.makefile("rb") as reader:

            def exchange(message: Message) -> Message:
                parent.sendall(json.dumps(message, allow_nan=False).encode() + b"\n")
                line = reader.readline()
                if not line:
                    raise EOFError("MuJoCo worker exited")
                response = json.loads(line)
                if not isinstance(response, dict) or "error" in response:
                    raise ValueError(f"MuJoCo rejected request: {response}")
                return response

            try:
                yield exchange
            finally:
                parent.close()
                reader.close()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()


class Lockstep:
    def __init__(
        self,
        session: str,
        generation: int,
        space: JointSpace,
        limits: ExecutionLimits,
        exchange: Exchange,
        *,
        prefix: str = "",
    ):
        self._exchange = exchange
        self._session = session
        self._width = len(space.joints)
        config = open_session(session, generation, space, limits)
        del config["op"]
        config["limits_rad"] = [list(pair) for pair in space.limits_rad]
        state = exchange(
            dict(
                op="bind",
                session=session,
                joints=[prefix + j for j in space.joints],
                limits_rad=config["limits_rad"],
            )
        )
        self.timestep_ns: int = state["timestep_ns"]
        if (
            not uint(self.timestep_ns)
            or not self.timestep_ns
            or self.timestep_ns > limits.max_hold_ns - limits.execution_reserve_ns
        ):
            raise ValueError("incompatible physics timestep")
        self._validate(state, 0)
        self.state = state
        config["preempt_latency_ns"] = self.timestep_ns
        self._pack = Pack(Config(**config))
        self._failed = False

    @property
    def now_ns(self) -> int:
        return self._pack.now_ns

    def _validate(self, state: Message, tick: int) -> None:
        if (
            not isinstance(state, dict)
            or state.get("session") != self._session
            or not uint(state.get("tick"))
            or state.get("tick") != tick
            or state.get("timestep_ns") != self.timestep_ns
        ):
            raise ValueError("wrong simulation acknowledgement")
        for key in ("positions_rad", "velocities_rad_s", "controls_rad"):
            values = state.get(key)
            if (
                not isinstance(values, list)
                or len(values) != self._width
                or not all(map(number, values))
            ):
                raise ValueError("invalid simulation state")

    def _require_live(self) -> None:
        if self._failed:
            raise RuntimeError("unknown physics outcome requires a fresh session")

    def handle(self, message: Message) -> Message:
        self._require_live()
        if (
            message.get("op") not in ("receive", "cancel", "retire")
            or "now_ns" in message
        ):
            raise ValueError("only tick() advances simulation time")
        if message["op"] == "receive":
            command = message["command"]
            hold = command["hold_ns"]
            if uint(hold) and hold % self.timestep_ns:
                return dict(event="unaligned_hold", id=command["id"], at_ns=self.now_ns)
            if command["not_before_ns"] > self.now_ns:
                return dict(event="too_early", id=command["id"], at_ns=self.now_ns)
            positions = command["positions_rad"]
            if isinstance(positions, list):
                message = dict(
                    message, command=dict(command, positions_rad=positions.copy())
                )
        try:
            return self._pack.handle(dict(message, now_ns=self.now_ns))
        except ValueError, OverflowError:
            if message["op"] != "receive":
                raise
            return dict(
                event="invalid_target", id=message["command"]["id"], at_ns=self.now_ns
            )

    def tick(self) -> list[Message]:
        self._require_live()
        pack = self._pack
        reports = []
        if pack.running is None:
            start = pack.handle(dict(op="advance", now_ns=self.now_ns))
            if start["event"] != "started":
                return [] if start["event"] == "idle" else [start]
            reports.append(start)
        running = pack.running
        assert running is not None
        target = pack.seen[running.id].positions_rad
        tick = self.now_ns // self.timestep_ns
        end = self.now_ns + self.timestep_ns
        release = running.due_ns == end
        self._failed = True
        try:
            state = self._exchange(
                dict(
                    op="step",
                    session=self._session,
                    tick=tick,
                    positions_rad=target,
                    release=release,
                )
            )
            self._validate(state, tick + 1)
            expected = state["positions_rad"] if release else target
            if state.get("applied_rad") != target or state["controls_rad"] != expected:
                raise ValueError("unexpected actuator inputs")
        except OSError, EOFError, ValueError, OverflowError:
            return [dict(event="controller_unknown", id=running.id, at_ns=self.now_ns)]
        self.state = state
        report = pack.handle(dict(op="advance", now_ns=end))
        if report["event"] == "expired":
            reports.append(report)
            report = pack.handle(dict(op="advance", now_ns=end))
        if release:
            reports.append(
                {**state, **report, "generation": pack.seen[running.id].generation}
            )
        self._failed = False
        return reports
