import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_ur7e import UR7e
from cosi_ur7e.capture import packet

ARM = Cell(
    ResourceMap(
        "trial",
        (Interface("joint_states", "arm", "observe"),),
        {"arm": frozenset({"C"})},
    ),
    {},
)
NAMES = (
    "shoulder_pan_joint",
    "shoulder_lift_joint",
    "elbow_joint",
    "wrist_1_joint",
    "wrist_2_joint",
    "wrist_3_joint",
)
POSITIONS = (1.0, 2.0, 3.0, 4.5, 5.25, 6.0)
RAW = dict(
    topic="/joint_states",
    source_id="publisher-A",
    publishers=1,
    source_ns=1_700_000_000_000_000_000,
    clock_id="ros",
    received_ns=42_000_000,
    names=NAMES,
    positions=list(POSITIONS),
)


def test_read_only_observation_binds_without_an_owner() -> None:
    pack = UR7e()
    assert pack.describe().joints == NAMES
    stream = pack.bind(ARM, "C", [RAW, RAW | {"received_ns": 43_000_000}])
    assert asdict(stream.binding)["resource"] == "arm"
    first, second = stream.samples
    assert first.source_ns == RAW["source_ns"]
    assert (first.received_ns, second.received_ns) == (42_000_000, 43_000_000)
    assert first.source_id == "publisher-A"
    assert first.positions_rad == (1.0, 2.0, 3.0, 4.5, 5.25, 6.0)
    assert first.publication_gap is None
    assert second.publication_gap is None
    assert not ARM.ownership


def test_reordered_prefixed_arm_ignores_finger() -> None:
    row = RAW | dict(
        names=[
            "finger",
            "ur_wrist_3_joint",
            "ur_elbow_joint",
            "ur_shoulder_pan_joint",
            "ur_wrist_1_joint",
            "ur_shoulder_lift_joint",
            "ur_wrist_2_joint",
        ],
        positions=[0.4, 6, 3, 1, 4.5, 2, 5.25],
        source_ns=0,
    )
    stream = UR7e(prefix="ur_").bind(ARM, "C", [row])
    assert next(stream.samples).positions_rad == (1.0, 2.0, 3.0, 4.5, 5.25, 6.0)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"names": NAMES[:-1], "positions": [1.0] * 5}, "missing"),
        ({"names": [*NAMES[:-1], NAMES[0]]}, "duplicate"),
        ({"positions": [1.0] * 5}, "length"),
        ({"positions": [1.0] * 5 + [float("nan")]}, "position"),
        ({"positions": [1.0] * 5 + [True]}, "position"),
        ({"publishers": 2}, "ambiguous"),
        ({"source_id": ""}, "source_id"),
        ({"source_ns": -1}, "source_ns"),
        ({"publication_sequence_number": True}, "publication"),
        ({"publication_sequence_number": -1}, "publication"),
        ({"reception_sequence_number": 2**64}, "reception"),
        ({"topic": "/other"}, "topic"),
    ],
)
def test_invalid_first_sample(change: dict, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        UR7e().bind(ARM, "C", [RAW | change, RAW])


def test_camera_access_does_not_authorize_arm_observations() -> None:
    cell = Cell(
        ResourceMap(
            "trial",
            (Interface("joint_states", "camera", "observe"),),
            {"camera": frozenset({"C"})},
        ),
        {},
    )
    with pytest.raises(PermissionError):
        UR7e().bind(cell, "C", [RAW])


def test_access_checked_before_reading() -> None:
    rows = iter([RAW])
    with pytest.raises(PermissionError):
        UR7e().bind(ARM, "B", rows)
    assert next(rows) == RAW


@pytest.mark.parametrize("requirement", ["verified_age", "bounded_hold", "retirement"])
def test_unsupported_capability(requirement: str) -> None:
    with pytest.raises(ValueError, match=requirement):
        UR7e().bind(ARM, "C", [], require={requirement})


def test_no_sample_and_probe_timeout() -> None:
    with pytest.raises(TimeoutError):
        UR7e().bind(ARM, "C", [])


@pytest.mark.parametrize(
    "change",
    [
        {"source_id": "publisher-B"},
        {"clock_id": "other"},
        {"publishers": 2},
        {"received_ns": 1},
        {"names": NAMES[:3], "positions": [0.0] * 3},
    ],
)
def test_interruption_is_terminal(change: dict) -> None:
    stream = UR7e().bind(ARM, "C", [RAW, RAW | change, RAW])
    next(stream.samples)
    with pytest.raises(ValueError):
        next(stream.samples)
    assert list(stream.samples) == []


@pytest.fixture
def joint_state() -> SimpleNamespace:
    stamp = SimpleNamespace(sec=9, nanosec=12)
    return SimpleNamespace(
        header=SimpleNamespace(stamp=stamp),
        name=list(NAMES),
        position=list(POSITIONS),
    )


def recorded(message: SimpleNamespace, **metadata: int | None) -> dict:
    info = {"publisher_gid": {"data": bytes([1, 2, 3])}, **metadata}
    row = packet(message, info, topic="/joint_states", publishers=1, received_ns=5)
    return json.loads(json.dumps(row, allow_nan=False))


def test_capture_keeps_arm_when_finger_is_nonfinite(
    joint_state: SimpleNamespace,
) -> None:
    joint_state.name.append("finger")
    joint_state.position.append(float("nan"))
    row = recorded(joint_state)
    assert row["positions"][-1] is None
    (sample,) = UR7e().bind(ARM, "C", [row]).samples
    assert sample.positions_rad == POSITIONS


def test_capture_cannot_hide_invalid_arm_joint(joint_state: SimpleNamespace) -> None:
    joint_state.position[2] = float("inf")
    row = recorded(joint_state)
    with pytest.raises(ValueError, match="position"):
        UR7e().bind(ARM, "C", [row])


def test_publication_gaps_survive_capture(joint_state: SimpleNamespace) -> None:
    unsupported = 2**64 - 1
    counters = [
        (10, 1),
        (15, 2),
        (16, 4),
        (None, 5),
        (20, 6),
        (21, 7),
        (unsupported, 8),
    ]
    rows = [
        recorded(
            joint_state, publication_sequence_number=pub, reception_sequence_number=rx
        )
        for pub, rx in counters
    ]
    assert rows[1]["publication_sequence_number"] == 15
    assert rows[1]["reception_sequence_number"] == 2
    samples = UR7e().bind(ARM, "C", rows).samples
    assert [
        (s.publication_sequence_number, s.reception_sequence_number, s.publication_gap)
        for s in samples
    ] == [
        (10, 1, None),
        (15, 2, 4),
        (16, 4, 0),
        (None, 5, None),
        (20, 6, None),
        (21, 7, 0),
        (None, 8, None),
    ]


@pytest.mark.parametrize("before", [(10,), (11,), (10, None)])
def test_publication_must_advance(before: tuple[int | None, ...]) -> None:
    rows = [RAW | {"publication_sequence_number": n} for n in (*before, 10, 12)]
    samples = UR7e().bind(ARM, "C", rows).samples
    for _ in before:
        next(samples)
    with pytest.raises(ValueError, match="publication"):
        next(samples)
    assert list(samples) == []


def test_source_time_cannot_step_back_from_latest_sample() -> None:
    rows = [
        RAW | {"source_ns": t, "received_ns": i} for i, t in enumerate([0, 90, 10, 91])
    ]
    samples = UR7e().bind(ARM, "C", rows).samples
    assert next(samples).source_ns == 0
    assert next(samples).source_ns == 90
    with pytest.raises(ValueError, match="source clock regressed"):
        next(samples)
    assert list(samples) == []


def test_ros_packet_preserves_observation_time_and_publisher(
    joint_state: SimpleNamespace,
) -> None:
    row = recorded(joint_state)
    sample = next(UR7e().bind(ARM, "C", [row]).samples)
    assert sample.source_ns == 9_000_000_012
    assert sample.source_id == "010203"
    assert sample.received_ns == 5
    assert sample.publication_sequence_number is None
    assert sample.reception_sequence_number is None
    assert sample.publication_gap is None
    with pytest.raises(ValueError, match="publisher"):
        packet(
            joint_state,
            {"publisher_gid": None},
            topic="/joint_states",
            publishers=1,
            received_ns=5,
        )
