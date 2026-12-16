from cosi.execution.protocol import open_session
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi_experiments.shared import MS, SPACE

CELL = Cell(
    ResourceMap(
        "stream",
        (
            Interface(SPACE.interface, "arm", "control"),
            Interface("camera", "camera", "observe"),
        ),
        {"camera": frozenset(["A"])},
    ),
    {"arm": Owned("A", 7)},
)
LIMITS = ExecutionLimits(5 * MS, 8 * MS)
SESSION = open_session("stream", 7, SPACE, LIMITS)


def target(elapsed_ns: int) -> float:
    phase = (elapsed_ns % 2_000_000_000) / 1_000_000_000
    return 0.8 - 1.6 * abs(phase - 1.0)
