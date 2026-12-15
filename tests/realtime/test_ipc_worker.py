from queue import SimpleQueue
from time import monotonic_ns

from cosi.execution.client import Message
from cosi.execution.link import Link, LinkWorker, Result


class BrokenLink(Link):
    def exchange(self, msg: Message, *, deadline_ns: int | None = None) -> Message:
        raise RuntimeError("Injected failure")


def test_worker_exception_reports_failure_and_closes_link() -> None:
    link = BrokenLink("", persistent=True)
    events: SimpleQueue[Message | Result | None] = SimpleQueue()
    worker = LinkWorker(link, events)
    request = worker.submit({"op": "poll", "id": 42}, monotonic_ns())
    assert events.get(timeout=1) == Result(request, None)
    worker.thread.join(timeout=1)
    assert not worker.thread.is_alive()
    assert link.closed
