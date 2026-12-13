# What to implement next

Pick one claim about a command. Follow the tree to a task, then repeat with the same example until the behavior has a test.

## Start with the handoff

The [command lifecycle](reference/command-lifecycle.md#ownership-transfer) defines the handoff. [TLX](../README.md#check-the-handoff) checks event order. The first [kernel](decisions/0002-pure-decision-kernel.md) test should answer one question. Can B take control only after the supervisor receives confirmation?

1. Run `pixi run --locked just check` for the model and three controls. Once the editable Python package is present, check it separately with `pixi run --locked python -c "import cosi"`.
2. Put the cases below in `tests/fixtures/handoff.json`. Check ownership after each event in `tests/kernel/test_handoff.py`. Keep the fixture independent of Python class names so a mock can reuse it.
3. [Verify the failure](../CONTRIBUTING.md#test-a-behavior-change-first) before implementing the transition in `src/cosi/kernel/step.py`. An import error only tells you that setup is incomplete.
4. Extend `just check` with Ruff, ty, and pytest. Keep the TLX checks. Use Hypothesis to vary the number of grant attempts before confirmation. None may succeed.

| Event sequence | Expected decision |
| --- | --- |
| Revoke A, request a grant for B before confirmation | Refuse the grant. |
| Revoke A, confirm retirement, request a grant for B | Grant B control. |
| Revoke A, lose the report, request the grant twice | Keep B blocked. The supervisor sees silence. |

In the lost-report case, the test harness drops the report. The supervisor receives no confirmation event.

## Choose the next task

```mermaid
flowchart TD
    Rule{"Is the allowed behavior clear?"}
    Rule -->|No| Gap{"What is unclear?"}
    Gap -->|Meaning| Action["Define the action and two equivalent inputs"]
    Gap -->|Ownership| Owner["Specify a permitted and a forbidden handoff"]
    Gap -->|Timing| Time["Choose a clock and test the exact boundary"]
    Rule -->|Yes| Enforce{"Can the responsible component enforce it?"}
    Enforce -->|No or unknown| Need{"Essential to the experiment?"}
    Need -->|Yes| Require["Require the capability or refuse the backend"]
    Need -->|No| Narrow["Narrow the claim and record the limit"]
    Enforce -->|Yes| Evidence{"Can the record reveal a violation?"}
    Evidence -->|No| Record["Specify the missing evidence and when to report unknown"]
    Evidence -->|Yes| Cases{"Can we predict both outcomes?"}
    Cases -->|No| Trace["Write one allowed trace and one forbidden trace"]
    Cases -->|Yes| Test["Write a failing test, then implement"]
```

## When can request 42 start?

Suppose the supervisor revokes A at 20 ms. Request 42 reaches the pack at 22 ms. The pack invalidates A's generation at 25 ms. All three times use the same mock clock.

| Claim | What the 22 ms arrival tells us |
| --- | --- |
| Owners never overlap | The [model](../spec/Handoff.tla) allows 42 to start. B must wait for confirmation that A's work has ended and cannot resume. |
| Old effects end within a time bound | For an illustrative 10 ms bound, check for effects at 29 and 30 ms. An old effect at 30 ms fails even if B never takes over. |
| No start after supervisor revocation | A start at 22 ms would fail. The pack would need to check revocation at the point of execution. Delayed notification alone cannot enforce this rule. |

Test the gap by requiring `RevokeA` before `Deliver42` and both before `InvalidateOldGeneration`. The existing `NoStartDuringTransfer` predicate also catches work that started **before** revocation. It cannot distinguish the two orders on its own.

The [Realtime mock](decisions/0003-realtime-first.md) should advance during a supervisor stall. Its response bound remains open. The model has no clock.
