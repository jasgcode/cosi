# What to implement next

Use this guide when adding a capability to COSI. To run an existing study, start with [the handoff tutorial](researcher.md). To connect a simulator or sensor, [choose a pack](reference/pack-design.md).

Pick one claim about a command. Follow the tree to a task, then repeat with the same example until the behavior has a test.

## Start with the handoff

The [Python kernel](../src/cosi/kernel/step.py) answers one question for one resource. Can the selected successor take control now? Each call to `step(state, event)` returns a decision and the state for the next call. No clock, I/O or device connection is needed.

Run `pixi run --locked just test tests/kernel -vv` to see the cases by name. Try the [stale confirmation](../tests/fixtures/handoff.json) in a Pixi Python session.

```pycon
>>> from cosi.kernel.step import Owned, RequestGrant, RetirementConfirmed, Revoke, step
>>> pending = step(Owned("A", 7), Revoke("A", successor="B")).state
>>> stale = step(pending, RetirementConfirmed(7))
>>> stale.outcome
'stale'
>>> early = step(stale.state, RequestGrant("B"))
>>> early.outcome
'refused'
>>> ready = step(early.state, RetirementConfirmed(8))
>>> ready.state
Transferring(successor='B', target_generation=8, status='confirmed')
>>> step(ready.state, RequestGrant("B")).state
Owned(owner='B', generation=8)

```

The [test harness](../tests/kernel/test_handoff.py) starts each case with a fresh owner and generation. The [model](../spec/Handoff.tla) fixes B as the successor, so the harness supplies B at revocation. Request 42 belongs to the execution scenario. The kernel relies on the pack’s retirement report to account for outstanding work.

### Read the fixture

The model uses `transferring` while neither agent can receive new approvals. A's previously dispatched request 42 may still be in flight. Confirmation makes B eligible. Only a separate grant changes the owner to B.

| Case | Expected outcome |
| --- | --- |
| `before_confirmation` | Refuse B's early request. |
| `confirmed_retirement` | Grant B control after the pack confirms retirement and installation of generation 8. |
| `lost_confirmation` | Refuse both attempts. The supervisor sees no report. |
| `refused_then_confirmed` | Refuse B, receive confirmation, then grant B’s new request. An early refusal must not block a later grant. |
| `stale_confirmation` | Record the report for 7 as stale and refuse B. Accept confirmation for 8 and grant B’s fresh request. |

Each `request_grant` represents a fresh decision. The final request in `refused_then_confirmed` has the same fields as the first. Replaying a cached reply for the same request ID is a separate test.

Pass only `event` to the kernel. The event name `retirement_confirmed` describes the pack’s claim. The kernel compares `installed_generation` with the pending target. The optional `expect_report` checks how the kernel classified the report.

A `drop` step tells the test harness to discard the report without calling the kernel. Check that ownership stays unchanged. These cases describe supervisor decisions. Test actual starts separately in the mock.

## Resource identity

Run `pixi run --locked just test tests/kernel/test_resources.py -vv` to replay the [seven cases](../tests/fixtures/resources.json) and the [boundary and generated tests](../tests/kernel/test_resources.py). Try this example in a Pixi Python session.

```pycon
>>> from cosi.kernel.resources import Cell, Interface, ResourceMap, check_access, confirm_retirement, handoff
>>> from cosi.kernel.step import Owned, RequestGrant, Revoke
>>> interfaces = (
...     Interface("joint", "arm", "control"),
...     Interface("pose", "arm", "control"),
...     Interface("rgb", "camera", "observe"),
... )
>>> resources = ResourceMap("trial", interfaces, {"camera": frozenset({"C"})})
>>> cell = Cell(resources, {"arm": Owned("A", 7)})
>>> pending = handoff(cell, "joint", Revoke("A", "B")).cell
>>> handoff(pending, "pose", RequestGrant("B")).outcome
'refused'
>>> check_access(pending, "rgb", "C", "observe").outcome
'allowed'
>>> ready = confirm_retirement(pending, "trial", "arm", 8).cell
>>> granted = handoff(ready, "pose", RequestGrant("B")).cell
>>> granted.ownership["arm"]
Owned(owner='B', generation=8)

```

Each decision returns a cell snapshot. Pass that snapshot into the next event. Both arm interfaces use the same ownership state. To see why the report names a subsystem, run `pixi run --locked just test -k same_generation_different_resources`. The arm and gripper both expect 8, but the gripper confirms first. Only its grant succeeds until the arm confirms.

## One bounded action

The [fifteen fixtures](../tests/fixtures/actions.json) describe an absolute joint target. The [codecs](../src/cosi/kernel/codecs.py) translate between a single row in the space’s joint order and a request with explicit joint names. Try the following example in a Pixi Python session.

```pycon
>>> from cosi.kernel.actions import JointSpace
>>> from cosi.kernel.codecs import decode_tensor, encode_tensor, decode_native, encode_native
>>> arm = JointSpace(
...     "arm.absolute.v1", "joint_position", "arm",
...     ("shoulder", "elbow", "wrist"),
...     ((-1, 1), (-1.5, 1.5), (-2, 2)), 20_000_000,
... )
>>> row = {"space": arm.id, "unit": "rad", "hold_ns": 20_000_000,
...        "values": [[0.25, -0.5, 0.75]]}
>>> first = decode_tensor(row, arm)
>>> names = ("wrist", "shoulder", "elbow")
>>> named = encode_native(first.action, joint_names=names)
>>> named["positions"]
[0.75, 0.25, -0.5]
>>> second = decode_native(named, arm)
>>> second.action == first.action
True
>>> encode_tensor(second.action) == row
True
>>> second.original["joint_names"]
('wrist', 'shoulder', 'elbow')

```

Here the wrist moves from the third column to the first. Check its value at that intermediate step. If both converters ignored the names, the final row would still match. Native encoding defaults to the space’s order. Supply the original names to reproduce the original ordering.

The [target](../src/cosi/kernel/actions.py) keeps the space, positions in radians and duration. Conversion raises `ActionError` on unknown fields, missing context, invalid limits or loss of a joint. A positions-only request cannot preserve velocities. Recheck access against the current cell with `check_action(cell, actor, first.action, arm)` before considering the request for execution.

## Execution protocol

Run `pixi run --locked just execution` to compare [Python](../src/cosi/execution/pack.py) and [Rust](../crates/cosi-executor/src/lib.rs). In [handoff_delayed_delivery](../tests/fixtures/execution.json), follow the two command IDs.

| Time | Supervisor | Each executor |
| --- | --- | --- |
| 10–12 ms | Approves and dispatches A’s 42. | Has yet to receive 42. |
| 20–35 ms | Revokes A, receives confirmation for generation 8 and grants B. | Installs generation 8 at 25 ms. |
| 40 ms | The old message arrives late. | Rejects 42 from generation 7. |
| 42–65 ms | Approves and dispatches B’s 43. | Starts 43 at 45 ms, detects the duplicate at 46 ms and completes at 65 ms. |

Both histories must contain only `[43]`. In `lost_start_report`, the pack records `[42]` while the supervisor sees `unknown`. See the [message rules](reference/command-lifecycle.md#scripted-execution-protocol). The test supplies times to make boundary cases reproducible.

### Bound the outstanding work

Check the [limits](reference/command-lifecycle.md#bounded-execution) before accepting a target. A short hold with a distant expiry can still arrive long after revocation. Run `pixi run --locked just execution` for the scripted boundary cases. Use `pixi run --locked just stress --handoff` to compare a full hold with a shorter one under the same cap. Compare terminal overruns separately from the time until the arm can transfer.

Can the pack interrupt a running hold? By default it drains. For a mock with [active preemption](reference/command-lifecycle.md#active-preemption), test the race between the stop and normal completion. In both cases the next owner still needs a matching retirement confirmation.

What if the supervisor cannot send a stop? Test the [local watchdog](reference/command-lifecycle.md#local-watchdog) with a frozen loop and with a closed pipe. Verify that expiry blocks queued starts and fresh retirement confirmations, even if the supervisor resumes.

What if the executor freezes too? Run the [independent controller trial](decisions/0003-realtime-first.md#freeze-the-executor). Check the end in the controller's own history before resuming execution. A later observation must preserve that time. Missing evidence blocks a transfer.

Is opening a socket for every exchange expensive? [Compare connection reuse](decisions/0003-realtime-first.md#measure-connection-reuse) with identical budgets first. Then inject a late report. Verify that a timeout blocks new work and retirement even if the controller finished.

Can the scheduler renew supervision while a report is late? [Test the IPC worker](decisions/0003-realtime-first.md#test-the-ipc-worker) with and without a renewal. If the scheduler responds quickly but cancellation still arrives late, inspect the outstanding controller exchange. Check on-time throughput before choosing a mode.

### Keep observations fresh

Can the policy keep up with capture? [Compare four strategies](reference/observation-streaming.md#compare-policies) with the same timing budget. If the queue ages out, sample the newest frame. If motion matters, test a bounded history and count missed turns. If inference alone consumes the freshness budget, change the model or task before changing the buffer.

Does image movement consume the budget? [Compare copying and borrowing in Python and Rust](reference/observation-streaming.md#camera-buffers). If borrowing loses frames, check how many slots the slowest reader pins. If acquisition improves, confirm that observation age at action start improves too.

## Choose the next task

```mermaid
flowchart TD
    Rule{"Is the rule clear?"}
    Rule -->|No| Define["Specify meaning, ownership or timing"]
    Rule -->|Yes| Enforce{"Can we enforce it?"}
    Enforce -->|No or unknown| Need{"Essential to this trial?"}
    Need -->|Yes| Require["Require the capability or refuse the backend"]
    Need -->|No| Narrow["Narrow the claim"]
    Enforce -->|Yes| Evidence{"Can we detect a violation?"}
    Evidence -->|No| Record["Define the missing evidence"]
    Evidence -->|Yes| Cases{"Know both outcomes?"}
    Cases -->|No| Trace["Write one allowed and one forbidden trace"]
    Cases -->|Yes| Test["Write a failing test, then implement"]
```

If meaning is unclear, compare two inputs for the same action. For ownership, specify a permitted and a forbidden handoff. For timing, name the clock and test the exact boundary. Record unknown outcomes when evidence is missing.

## Build the first shared-robot trial

**Current status.** Paired scripted studies (`stay`, `copy`, `switch`, and `lost` confirmation) already run through `cosi.experiments` with SHA-256 run-bound sessions, SQLite journals, offline replay, and `results.jsonl`. Live Realtime combined trials with A, B, and observer C sharing continuous camera/joint observations, multi-sample trajectories, and physical hardware motion packs remain open. Compare A alone with A, B and observer C on one mock resource, make ownership history, delayed commands and missing evidence easy to inspect, and count missed deadlines in the results.

Keep [storage-load measurements](decisions/0003-realtime-first.md#storage-load) available for diagnosis. Revisit device placement or checkpoint scheduling when a concrete deployment needs a timing target.

| Stage | Evidence to collect |
| --- | --- |
| [Resource identity](#resource-identity) | Verified in Python. Joint and Cartesian control share arm ownership. Camera reads stay independent. |
| [One bounded action](#one-bounded-action) | Verified in Python. Both input formats agree on the joint targets, units, duration and access decision. Each retains its original evidence. |
| [Execution protocol](#execution-protocol) | Fifteen scripted cases run against Python and Rust. After retirement, delayed 42 and duplicated 43 produce one start of 43. |
| [Realtime mock](decisions/0003-realtime-first.md#first-integration-check) | Both mocks reject expired work and complete valid work during supervisor silence. Both check the issued horizon, report observed overruns and support an optional watchdog. A separate mock controller can end a hold during executor suspension. |
| [Observation streaming](reference/observation-streaming.md) | Python captures during inference. Both executors reject commands that expire in transit. Compare age at start and tracking error across the whole trial. |
| [In-memory supervisor](reference/command-lifecycle.md#in-memory-supervisor) | Both executors run 16 scenarios. Withhold retirement and check that a fresh grant fails. Deliver it and check that only a new request can succeed. |
| [Durable journal](reference/command-lifecycle.md#durable-decision-journal) | Both executors run 20 cases. Kill the supervisor before release and after a start. Recover the same approval with unknown execution. Check [grouped evidence](reference/command-lifecycle.md#grouped-evidence) through rollback, lost acknowledgment and idle flushes. |
| [Offline replay](reference/command-lifecycle.md#offline-decision-replay) | Recompute decisions and identify the first mismatch. Preserve unknown execution outcomes without contacting a device. |
| [Scientific episodes](reference/command-lifecycle.md#scientific-episodes) | Both mocks run 16 scripted cases. Rescore the saved attempt independently from decision replay. Withhold confirmation and separate a blocked transfer from missing tracking evidence. |
| [Experiment manifests](reference/command-lifecycle.md#experiment-manifests) | Python and Rust run paired scripted reversals. The Python package accepts policy functions, binds attempts to `run.json`, and scores each comparison on its own complete pairs. |
| [Read-only packs](reference/pack-design.md) | `cosi-ur7e`, `cosi-realsense`, `cosi-sim` observations, `cosi-efe`, and `packs/rviz` validate reader access, schemas, clock monotonicity, and publication gaps without motion authority. |
| [Lockstep MuJoCo](../packs/sim/README.md#lockstep-execution-in-mujoco) | `cosi_sim.execution.Lockstep` and `Plant` verify position-servo binding, whole-step holds, release latching, preemption, retirement draining, and fail-closed session sealing. |
| Combined trial | Run A, B and observer C together under Realtime. Delay 42, then repeat with a lost retirement report. Measure queue delay, observation age at application, deadline misses and time to the last old effect. |

The early mock tests isolate execution with scripted inputs. Require the full [command lifecycle](reference/command-lifecycle.md) before claiming end-to-end behavior.

## Choose an integration

```mermaid
flowchart TD
    Start{"What changes?"}
    Start -->|Agent or policy| Map["Reuse or adapt the action mapping"]
    Start -->|Robot or simulator| Pack["Reuse or add a pack"]
    Start -->|Executor| Runtime{"Can the backend enforce the checks?"}
    Runtime -->|Yes| Reuse["Reuse backend execution"]
    Runtime -->|No| Need{"Can COSI prevent a late start?"}
    Need -->|Yes| Evaluate["Test an independent executor"]
    Need -->|No| Limit["Narrow the claim or refuse the backend"]
    Map & Pack & Reuse & Evaluate --> Test["Run contract tests and Realtime fault cases"]
    Test --> Evidence{"Does the evidence support the claim?"}
    Evidence -->|Yes| Accept["Accept the tested scope"]
    Evidence -->|No| Limit
```

- **Agent or policy.** Keep the adapter if it preserves units, frames and sample times. Reject unsupported semantics.
- **Robot or simulator.** Check the configured pack's capabilities against the trial. Add a pack only for missing backend support.
- **Executor.** Measure the time to the last old effect under load. Compare it with the trial's required bound before choosing a native implementation.

For read-only integration, start with the [UR7e pack](../packs/ur7e/README.md), [RealSense pack](../packs/realsense/README.md), and [binding checks](reference/pack-design.md). The [Lyrical mock check](../packs/ur7e/README.md#check-the-lyrical-mock) passed. Next, verify the physical arm’s identity and capture a read-only trace before claiming hardware compatibility.

For a simulated arm, [check joint order and clock identity](../packs/sim/README.md) against the same pose in each backend, or test position-servo control with [MuJoCo lockstep execution](../packs/sim/README.md#lockstep-execution-in-mujoco). For [Embodied First Exam](../packs/efe/README.md), bind the service’s public observations in the expected setting. Keep benchmark grades separate from COSI tracking scores.

For motion, start with the mock, then test a simulator pack. Check a ROS 2 or hardware pack separately. If the controller can start queued work after the pack loses control, changing languages cannot close that gap.

## When can request 42 start?

Suppose the supervisor revokes A at 20 ms. Request 42 reaches the pack at 22 ms. The pack invalidates A's generation at 25 ms. All three times use the same mock clock.

| Claim | What the 22 ms arrival tells us |
| --- | --- |
| Owners never overlap | The [model](../spec/Handoff.tla) allows 42 to start. B must wait for confirmation that A's work has ended and cannot resume. |
| Old effects end within a time bound | For an illustrative 10 ms bound, check for effects at 29 and 30 ms. An old effect at 30 ms fails even if B never takes over. |
| No start after supervisor revocation | A start at 22 ms would fail. The pack would need to check revocation at the point of execution. Delayed notification alone cannot enforce this rule. |

The `NoStartInRevocationGap` control finds a state after `RevokeA` and before `InvalidateOldGeneration` where request 42 can start next. For the mock, deliver 42 during that interval and inspect the actual start. Work that started before revocation would miss this case.

The [Realtime mock](decisions/0003-realtime-first.md) advances during a supervisor stall. Its response bound remains open. The model has no clock.
