import argparse
import json
from importlib import import_module
from math import isfinite
from time import monotonic, monotonic_ns
from typing import Any


def packet(
    message: Any,
    info: dict[str, Any],
    *,
    topic: str,
    publishers: int,
    received_ns: int,
) -> dict[str, Any]:
    gid = info.get("publisher_gid")
    if not gid or not any(gid["data"]):
        raise ValueError("unknown publisher identity")
    stamp = message.header.stamp
    if not 0 <= stamp.nanosec < 1_000_000_000:
        raise ValueError("invalid source timestamp")
    return dict(
        topic=topic,
        publishers=publishers,
        source_id=bytes(gid["data"]).hex(),
        source_ns=stamp.sec * 1_000_000_000 + stamp.nanosec,
        clock_id="ros",
        received_ns=received_ns,
        names=list(message.name),
        positions=[value if isfinite(value) else None for value in message.position],
        publication_sequence_number=info.get("publication_sequence_number"),
        reception_sequence_number=info.get("reception_sequence_number"),
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Capture JointState observations as JSON lines"
    )
    parser.add_argument("--topic", default="/joint_states")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args()
    if args.count <= 0 or not isfinite(args.timeout) or args.timeout <= 0:
        parser.error("count and timeout must be positive")
    ros = import_module("rclpy")
    joint_state = import_module("sensor_msgs.msg").JointState
    qos = import_module("rclpy.qos").qos_profile_sensor_data
    with ros.init(args=[]):
        node = ros.create_node("cosi_ur7e_observer")
        try:
            count = 0
            source_id = None
            topic = node.resolve_topic_name(args.topic)

            def receive(message: Any, info: dict[str, Any]) -> None:
                nonlocal count, source_id
                received = monotonic_ns()
                row = packet(
                    message,
                    info,
                    topic=topic,
                    publishers=node.count_publishers(topic),
                    received_ns=received,
                )
                if row["publishers"] != 1 or source_id not in (None, row["source_id"]):
                    raise ValueError("ambiguous or changed publisher")
                source_id = row["source_id"]
                print(json.dumps(row, allow_nan=False), flush=True)
                count += 1

            node.create_subscription(joint_state, topic, receive, qos)
            while count < args.count:
                previous = count
                deadline = monotonic() + args.timeout
                while previous == count:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"no sample on {topic}")
                    ros.spin_once(node, timeout_sec=remaining)
        finally:
            node.destroy_node()


if __name__ == "__main__":
    main()
