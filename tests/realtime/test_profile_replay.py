import json
from pathlib import Path

import pytest

from cosi_experiments.profile_replay import check_replies, workload


def test_profile_trace(tmp_path: Path) -> None:
    exchanges = list(workload(2))
    assert [request["op"] for request, _ in exchanges] == [
        "open",
        "receive",
        "advance",
        "advance",
        "receive",
        "advance",
        "advance",
    ]
    assert [reply["event"] for _, reply in exchanges] == [
        "opened",
        "received",
        "started",
        "completed",
        "received",
        "started",
        "completed",
    ]
    path = tmp_path / "replies.jsonl"
    path.write_text("".join(json.dumps(reply) + "\n" for _, reply in exchanges))
    check_replies(path, 2)
    with pytest.raises(ValueError):
        check_replies(path, 1)
    with pytest.raises(ValueError):
        check_replies(path, 3)
    path.write_text(path.read_text().replace("started", "expired", 1))
    with pytest.raises(ValueError, match="reply 3"):
        check_replies(path, 2)
