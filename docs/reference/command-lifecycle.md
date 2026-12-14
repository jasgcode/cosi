# Command lifecycle

An approval records permission at a point in time. A start requires separate evidence from the pack. The evaluation harness scores the task independently of both.

## What the kernel checks today

The [action tests](../../tests/kernel/test_actions.py) cover conversion and current access. A positive integer `hold_ns` describes one requested hold interval. The space sets its maximum. The mock fixture uses 20 ms. After the interval, the sample supplies no further targets. Controller behavior at that boundary is still unspecified.

A duration alone gives no start time or permission to dispatch. A future execution protocol must bind an approved target to a session, generation and expiration, then recheck them before work starts.

## Proposed runtime rules

| Stage | Observable outcome |
| --- | --- |
| Submit | The kernel checks authority, resources, limits, and freshness. It refuses with a reason or proposes approval. |
| Commit | The shell records the input, decision, and budget reservation together. If the write is uncertain, dispatch stays blocked pending recovery. |
| Dispatch | After the write, the shell rechecks session, owner, generation, state, and time. It records whether it sent or suppressed the command. |
| Start | The pack checks ownership generation, expiry, and duplicates at the last point where it can prevent a start. Queued work remains subject to these checks. |
| Report | The record distinguishes receipt, start, and completion. Missing evidence leaves execution unknown. |

A deadline is exclusive. At tick 100, a command with deadline 100 has expired. Delivery never extends the deadline.

Within one session, an identical retry by the same caller returns the recorded decision and current evidence. Reusing the request ID with different content is a conflict. A lost reply alone never authorizes another start.

## Ownership transfer

In the proposed shared-robot trial, A and B use different interfaces to the same arm. Both requests resolve to one resource before arbitration. C retains read access to the camera throughout the transfer. The current model covers the two owners only.

A **generation** identifies one period of ownership. The [TLA+ model](../../spec/Handoff.tla) starts with A's request 42 in flight under generation 7.

| Event | Result |
| --- | --- |
| The supervisor revokes A. | The supervisor expects generation 8 for this arm. B waits. Request 42 can still start before the pack learns of revocation. |
| The pack installs generation 8. | It rejects further arrivals from generation 7. Any running work must end before the pack confirms retirement. |
| A delayed confirmation for generation 7 arrives. | Record it as stale. It cannot authorize B or undo a valid confirmation for 8. |
| The supervisor receives confirmation for 8. | A fresh request from B can succeed. If this report is lost, B stays blocked. |
| Request 42 arrives after the grant. | The pack rejects 42 because it carries generation 7. |
| B's valid request 43 reaches the pack. | The mock starts 43. |

The [cell](../../src/cosi/kernel/resources.py) checks the report’s session and selects the named subsystem. The [handoff kernel](../../src/cosi/kernel/step.py) compares the installed generation with that subsystem’s pending target. A gripper report for 8 cannot confirm the arm, even if both are waiting for 8. The future shell must authenticate the reporting pack and verify which subsystems it may speak for.

An allowed access check answers who may use an interface now. Command validation, dispatch and evidence of motion remain separate.

**Python boundary case.** A report ahead of the target blocks the pending transfer, even if a matching report arrived earlier. A subsequent report for the target cannot clear that block. The model covers only generations 7 and 8. Recovery after a disagreement remains open.

For this ordering, the proposed mock should record exactly one start, `[43]`. If 42 arrives before invalidation and starts, it must end before B takes control.

The [model checks](../../README.md#check-the-handoff) cover the handoff. Deadlines, persistence, and retries remain proposed runtime behavior.
