# Change the handoff model

Write the expected event order and observable outcome first. Keep supervisor revocation separate from generation invalidation at the robot adapter (the pack). Request 42 can arrive between them.

Edit transitions and invariants in [Handoff.tla](Handoff.tla). Keep the [normal](Handoff.cfg) and [broken](HandoffBroken.cfg) configurations identical except for the generation check.

Run `pixi run --locked just model`, then `pixi run --locked just controls`. Each control must produce TLX exit 12 and name the expected violation.

Run `pixi run --locked just test tests/test_model_traces.py` to replay the control traces through the Python kernel. When you add or rename an action, map it in [that test](../tests/test_model_traces.py).

- `NoOldWorkAfterGrant` fails with generation checking disabled.
- `NoSuccessfulHandoff` fails when the pack rejects 42 and starts 43.
- `NoLostReport` fails when a retirement report goes missing.
- `NoStartInRevocationGap` fails when 42 can start after revocation but before invalidation. The trace ends just before the possible start.
- `NoGrantAfterStaleRefusal` fails when B is refused after a report for 7 and granted control after confirmation for 8.
- `NoExpiryDuringTransfer` fails when the watchdog expires with 42 running after invalidation. `ExpiryBlocksExecution` forbids subsequent starts and new confirmations.

Keep `report` specific to the current transfer. `EligibilityMatchesReport` checks that receiving a stale report leaves eligibility unchanged, even after a valid confirmation.

Report unexpected results with the configuration, property and shortest useful [trace](../docs/reference/verification.md#interpret-the-tlx-results).
