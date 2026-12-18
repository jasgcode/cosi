from dataclasses import replace

import pytest

from cosi.execution.camera import Layout
from cosi.kernel.observations import Requirements
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_realsense import Calibration, Cameras, Packet, RealSense, bind

DEVICES = {
    "wrist": RealSense("A", "/lab/wrist"),
    "overhead": RealSense("B", "/lab/overhead"),
}
K = (100.0, 0.0, 1.0, 0.0, 100.0, 0.5, 0.0, 0.0, 1.0)
CAL = Calibration(K, "plumb_bob", (0.0,) * 5)


def packet(role: str, stream: str, index: int) -> Packet:
    color = stream == "rgb"
    suffix = "color/image_raw" if color else "depth/image_rect_raw"
    layout = Layout(
        2,
        1,
        "rgb8" if color else "16UC1",
        8 if color else 4,
        not color,
        f"{role}_{stream}_optical",
    )
    return Packet(
        serial=DEVICES[role].serial,
        topic=f"/lab/{role}/{suffix}",
        publisher=f"gid-{index}",
        layout=layout,
        calibration=CAL,
        pixels=bytes([index]) * layout.size,
        depth_unit_m=None if color else 0.001,
        source_ns=5000 + index,
        captured_ns=100 + index,
        received_ns=110 + index,
        publication=100 * index,
    )


FIRST = {
    f"{role}.{stream}": packet(role, stream, 2 * i + j)
    for i, role in enumerate(DEVICES)
    for j, stream in enumerate(("rgb", "depth"), 1)
}
RGB = FIRST["wrist.rgb"]
DEPTH = FIRST["wrist.depth"]
BOTH = Requirements(tuple(FIRST), 50, 5)
WRIST = Requirements(("wrist.rgb",), 50, 0)
CELL = Cell(
    ResourceMap(
        "study",
        tuple(
            Interface(s, s.split(".")[0], "observe")
            for s in (*FIRST, "wrist.depth_aligned")
        ),
        {"wrist": frozenset({"reader", "local"}), "overhead": frozenset({"reader"})},
    ),
    {},
)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"serial": "B"}, "serial"),
        ({"topic": "/other/color/image_raw"}, "topic"),
        ({"publishers": 2}, "publisher"),
    ],
    ids=["wrong-device", "wrong-namespace", "ambiguous-publisher"],
)
def test_binding(change: dict, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        bind(CELL, "reader", DEVICES, FIRST | {"wrist.rgb": replace(RGB, **change)})


def test_duplicate_physical_device() -> None:
    devices = DEVICES | {"overhead": RealSense("A", "/lab/overhead")}
    with pytest.raises(ValueError, match="duplicate"):
        bind(CELL, "reader", devices, FIRST)


def test_missing_required_depth() -> None:
    with pytest.raises(ValueError, match="missing"):
        bind(
            CELL,
            "reader",
            DEVICES,
            {k: v for k, v in FIRST.items() if k != "overhead.depth"},
        )


def test_permission_before_probe() -> None:
    with pytest.raises(PermissionError):
        bind(CELL, "local", DEVICES, {})


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"pixels": b"short"}, "size"),
        ({"depth_unit_m": 0.0}, "unit"),
        ({"calibration": Calibration((0.0,) * 9, "plumb_bob", ())}, "calibration"),
        ({"layout": RGB.layout, "pixels": RGB.pixels}, "encoding"),
    ],
    ids=["payload-length", "depth-scale", "uncalibrated", "encoding"],
)
def test_invalid_depth(change: dict, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        bind(CELL, "reader", DEVICES, FIRST | {"wrist.depth": replace(DEPTH, **change)})


ALIGNED = {"wrist": RealSense("A", "/lab/wrist", ("rgb", "depth_aligned"))}
RAW_ALIGNED = replace(DEPTH, topic="/lab/wrist/aligned_depth_to_color/image_raw")


def test_aligned_depth_is_distinct() -> None:
    aligned = replace(
        RAW_ALIGNED,
        layout=replace(DEPTH.layout, optical_frame=RGB.layout.optical_frame),
    )
    rig = bind(
        CELL, "reader", ALIGNED, {"wrist.rgb": RGB, "wrist.depth_aligned": aligned}
    )
    assert rig.bindings["wrist.depth_aligned"].depth_unit_m == 0.001
    assert (
        rig.select("reader", Requirements(("wrist.depth",), 50, 0), 120)
        == "unknown_source"
    )


def test_aligned_geometry_must_match_color() -> None:
    with pytest.raises(ValueError, match="layout"):
        bind(
            CELL,
            "reader",
            DEVICES,
            FIRST,
            expected_layouts={"wrist.rgb": replace(RGB.layout, stride=6)},
        )
    with pytest.raises(ValueError, match="aligned"):
        bind(
            CELL,
            "reader",
            ALIGNED,
            {"wrist.rgb": RGB, "wrist.depth_aligned": RAW_ALIGNED},
        )


@pytest.fixture
def rig(engine: str, mode: str) -> Cameras:
    return bind(CELL, "reader", DEVICES, FIRST, engine=engine, mode=mode, capacity=2)


def test_four_independent_streams(rig: Cameras) -> None:
    images = rig.select("reader", BOTH, 120)
    assert not isinstance(images, str)
    assert [im.source for im in images] == list(FIRST)
    assert [im.stamp.publication for im in images] == [100, 200, 300, 400]
    for image, row in zip(images, FIRST.values(), strict=True):
        assert image.layout == row.layout
        assert image.pixels.readonly and bytes(image.pixels) == row.pixels
        assert image.stamp.source_ns == row.source_ns
        assert image.stamp.publication_gap is None
        image.pixels.release()


def test_skew_only_blocks_joint_request(rig: Cameras) -> None:
    assert (
        rig.publish(
            "wrist.rgb",
            replace(
                RGB, source_ns=5030, captured_ns=130, received_ns=135, publication=101
            ),
        )
        == "accepted"
    )
    assert rig.select("reader", BOTH, 140) == "skew"
    result = rig.select("reader", WRIST, 140)
    assert not isinstance(result, str)
    assert result[0].stamp.publication == 101
    result[0].pixels.release()


def test_expiry_and_missing(rig: Cameras) -> None:
    assert rig.select("reader", BOTH, 113) == "missing"
    assert rig.select("reader", BOTH, 151) == "stale"


def test_readers_and_buffer_pressure(rig: Cameras, mode: str) -> None:
    assert rig.select("local", BOTH, 120) == "refused"
    held = rig.select("local", WRIST, 120)
    assert not isinstance(held, str)
    for i in (1, 2):
        status = rig.publish(
            "wrist.rgb",
            replace(
                RGB,
                source_ns=RGB.source_ns + i,
                captured_ns=101 + i,
                received_ns=111 + i,
                publication=100 + i,
                pixels=bytes([9]) * 8,
            ),
        )
        assert status == ("full" if i == 2 and mode == "borrow" else "accepted")
    current = rig.select("reader", WRIST, 120)
    assert not isinstance(current, str)
    assert (
        bytes(held[0].pixels) == RGB.pixels
        and bytes(current[0].pixels) == bytes([9]) * 8
    )
    held[0].pixels.release()
    current[0].pixels.release()


def test_unknown_capture_clock(engine: str, mode: str) -> None:
    rows = {k: replace(v, captured_ns=None) for k, v in FIRST.items()}
    with pytest.raises(ValueError, match="clock"):
        bind(CELL, "reader", DEVICES, rows, engine=engine, mode=mode)
    rig = bind(
        CELL, "reader", DEVICES, rows, engine=engine, mode=mode, timing="receipt"
    )
    images = rig.select("reader", BOTH, 155)
    assert not isinstance(images, str)
    for image in images:
        assert image.stamp.captured_ns is None and image.stamp.timing == "receipt"
        image.pixels.release()


def test_gap_on_one_stream(rig: Cameras) -> None:
    assert (
        rig.publish(
            "wrist.rgb",
            replace(
                RGB, source_ns=5005, captured_ns=105, received_ns=115, publication=104
            ),
        )
        == "accepted"
    )
    images = rig.select("reader", BOTH, 120)
    assert not isinstance(images, str)
    assert [im.stamp.publication_gap for im in images] == [3, None, None, None]
    for image in images:
        image.pixels.release()


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"publisher": "new"}, "publisher"),
        ({"publication": 100}, "sequence"),
        ({"source_ns": 5000}, "clock"),
        ({"layout": replace(RGB.layout, stride=9), "pixels": bytes(9)}, "layout"),
        ({"calibration": replace(CAL, k=(101.0, *K[1:]))}, "calibration"),
    ],
    ids=["restart", "duplicate", "regression", "profile", "calibration"],
)
def test_interrupted_binding(change: dict, error: str) -> None:
    rig = bind(CELL, "reader", DEVICES, FIRST)
    with pytest.raises(ValueError, match=error):
        rig.publish("wrist.rgb", replace(replace(RGB, publication=101), **change))
    assert rig.select("reader", BOTH, 120) == "disconnected"
    with pytest.raises(ValueError, match="disconnected"):
        rig.publish("wrist.rgb", replace(RGB, publication=102))


def test_disconnect_is_local() -> None:
    rig = bind(CELL, "reader", DEVICES, FIRST)
    rig.disconnect("overhead")
    assert rig.select("reader", BOTH, 120) == "disconnected"
    images = rig.select("reader", WRIST, 120)
    assert not isinstance(images, str)
    assert images[0].stamp.publication == 100
    images[0].pixels.release()
