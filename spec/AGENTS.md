# Change the handoff model

Write the expected event order and observable outcome first. Keep supervisor revocation separate from generation invalidation at the robot adapter (the pack). Request 42 can arrive between them.

Edit transitions and invariants in [Handoff.tla](Handoff.tla). Keep the [normal](Handoff.cfg) and [broken](HandoffBroken.cfg) configurations identical except for the generation check.

Run `pixi run --locked just model` from the repository root, then `pixi run --locked just controls`. Each control must produce TLX exit 12 and name the expected violation.

- `NoOldWorkAfterGrant` fails with generation checking disabled.
- `NoSuccessfulHandoff` fails when the pack rejects 42 and starts 43.
- `NoLostReport` fails when a retirement report goes missing.

The [recipe](../justfile) treats these counterexamples as success. For unexpected results, report the configuration, property and shortest useful [trace](../README.md#check-the-handoff). Identify the first transition that breaks the rule.
