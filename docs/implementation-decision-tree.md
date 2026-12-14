# What to implement next

Pick one claim about a command. Follow the tree to a task, then repeat with the same example until the behavior has a test.

## Start with the handoff

The [command lifecycle](reference/command-lifecycle.md#ownership-transfer) defines the handoff. [TLX](../README.md#check-the-handoff) checks event order. The first [kernel](decisions/0002-pure-decision-kernel.md) test should answer one question. Can B take control only after the supervisor receives confirmation?

1. Run `pixi run --locked just check` for the [Python suite](../CONTRIBUTING.md#run-the-verification-suite), handoff model and five controls.
2. Load each [shared handoff case](../tests/fixtures/handoff.json) from a fresh copy of `initial`. In `tests/kernel/test_handoff.py`, check `expect_owner` after each step, `expect_grant` on each grant attempt and `expect_report` when present.
3. [Verify the failure](../CONTRIBUTING.md#test-a-behavior-change-first) before implementing the transition in `src/cosi/kernel/step.py`. An import error only tells you that setup is incomplete.
4. Rerun `just check` inside Pixi. Use Hypothesis to vary how many times B asks before confirmation. Refuse every early attempt. After confirmation, grant a fresh request from B.

### Read the fixture

The [model](../spec/Handoff.tla) uses `transferring` while neither agent can receive new approvals. A's previously dispatched request 42 may still be in flight. Confirmation makes B eligible. Only a separate grant changes the owner to B.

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

After the kernel handoff passes, extend the same example in this order. Each row describes a proposed test.

| Stage | Evidence to collect |
| --- | --- |
| Resource identity | A requests joint control and B requests Cartesian control of the same arm. They compete for one resource. C can still read the camera. |
| One bounded action | A tensor and a native request for the same joint target agree on units, timing and effective target. Keep both originals. Reject unsupported fields that change the action. |
| Execution protocol | Distinguish approval, dispatch, receipt, start and completion. Deliver 42 after retirement and 43 twice. Only 43 starts, once. |
| [Realtime mock](decisions/0003-realtime-first.md#first-integration-check) | Stall the supervisor. Inspect the mock's independent clock, refusals and starts. Exercise expiry at equality and the revocation gap below. |
| Journal and replay | Replace the test record with durable decisions before dispatch. Replay the decisions offline. Preserve unknown execution outcomes without contacting a device. |
| Combined trial | Run A, B and observer C together. Delay 42, then repeat with a lost retirement report. Measure queue delay, observation age at application, deadline misses and time to the last old effect. |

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

Start with the mock, then test a simulator pack. Check a ROS 2 or hardware pack separately. If the controller can start queued work after the pack loses control, changing languages cannot close that gap.

## When can request 42 start?

Suppose the supervisor revokes A at 20 ms. Request 42 reaches the pack at 22 ms. The pack invalidates A's generation at 25 ms. All three times use the same mock clock.

| Claim | What the 22 ms arrival tells us |
| --- | --- |
| Owners never overlap | The [model](../spec/Handoff.tla) allows 42 to start. B must wait for confirmation that A's work has ended and cannot resume. |
| Old effects end within a time bound | For an illustrative 10 ms bound, check for effects at 29 and 30 ms. An old effect at 30 ms fails even if B never takes over. |
| No start after supervisor revocation | A start at 22 ms would fail. The pack would need to check revocation at the point of execution. Delayed notification alone cannot enforce this rule. |

The `NoStartInRevocationGap` control finds a state after `RevokeA` and before `InvalidateOldGeneration` where request 42 can start next. For the mock, deliver 42 during that interval and inspect the actual start. Work that started before revocation would miss this case.

The [Realtime mock](decisions/0003-realtime-first.md) should advance during a supervisor stall. Its response bound remains open. The model has no clock.
