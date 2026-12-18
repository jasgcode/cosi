# Embodied First Exam

This optional pack reads current proprioception from the official [Embodied First Exam client](https://github.com/mll-lab-nu/embodied-first-exam/tree/main/embodied_first_exam/standard). It supports [Standard and Realtime](../../docs/concepts.md#three-evaluation-settings) services using [eai-standard/3.0](https://github.com/mll-lab-nu/embodied-first-exam/blob/main/docs/protocol/eai-standard.md). Privileged tasks use a different interface.

## Capture public observations

Use the task’s supplied `rcb_client.Robot` where the harness permits it. In the client environment, make `packs/efe` importable. Capture works on Python 3.11+ without loading the COSI kernel. On Python 3.14 install `.` and `./packs/efe` together from the checkout.

```py
import json
from rcb_client import Robot
from cosi_efe import capture

robot = Robot()
with open("exam.jsonl", "x") as output:
    row = capture(robot, run="attempt-01")
    print(json.dumps(row, allow_nan=False), file=output)
```

Reuse the same client and file within one attempt. The adapter calls `spec()` and `get_obs(cameras=[], last_s=0)`. It requests no pixels and exposes no submit, reset or finish methods. The service owns the clock and reset budget. Calls can consume wall time. Start a new file and choose a fresh run ID after a reset.

## Bind a recording

Enter the COSI Pixi shell with the recording in your working directory. Register a read-only resource, choose the expected setting and consume the stream while the file is open.

```python
import json
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi_efe import bind

resources = ResourceMap(
    "study-1",
    (Interface("efe.proprio", "robot", "observe"),),
    {"robot": frozenset({"reader"})},
)
with open("exam.jsonl") as source:
    stream = bind(
        Cell(resources, {}), "reader", map(json.loads, source), setting="standard"
    )
    description = stream.binding.description
    for sample in stream.samples:
        print(sample.steps, dict(zip(description.layout, sample.values, strict=True)))
```

For Realtime use `setting="realtime"` and retain the declared slowdown. For a live client in the same interpreter, pass a lazy iterable of capture calls instead of the file iterator. Binding checks reader permission before pulling the first packet. Direct capture still uses the exam’s own permissions.

- Record the binding alongside the exam task and attempt identifiers from the authorized harness. Keep blinded identifiers intact.
- Use the native layout and step counter. A joint name alone cannot establish radians, units or command semantics. `native_actions` lists advertised names and excludes `not_yet`.
- Compare `sim_time_s`, the exam budget clocks `time_s` and `time_left_s`, and the host’s `received_ns` separately. Missing clocks stay unknown.
- An episode ending stops the reader. Only the exam verifier can establish success. A capture is neither a grade nor a scored COSI episode.

Run `pixi run --locked just test tests/contracts/test_efe.py` without Harbor or a model subscription. Both paths were checked on loopback with the upstream service code and toy models. The Realtime check read the initial paused state at a declared slowdown of 2. Advancing episodes and graded benchmark runs remain untested.
