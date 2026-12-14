# 0003. Evaluate in Realtime first

**Status** Accepted as the primary evaluation setting.

## Decision

In Realtime, the world advances while the policy thinks and the supervisor waits. The first mock should keep advancing even if the supervisor stalls.

A paused simulator could let request 42 arrive before its deadline simply because the clock stopped during a journal write. That would hide the [late dispatch case](0002-pure-decision-kernel.md#why-the-clock-is-an-input).

## First integration check

Delay a queued command in the mock until its expiry. Stall the supervisor across that instant. Verify from the mock's own clock and event history that it advanced and refused the start. A silent mock could also produce zero starts.

Run a separate case with a valid command that starts. Neither case establishes a physical response bound.

## What to measure

- How old was the observation when the controller applied the first and last targets?
- How long after revocation did the last effect of the previous owner's work occur?
- Of all scheduled attempts, how many missed deadlines, were refused, or lacked execution evidence?

Schedule arrivals independently of completion. Compare timestamps only on a common clock or with a known error bound. The [handoff model](../../spec/Handoff.tla) checks event ordering and establishes no physical time bound.

## Trade-off

Timing variation makes failures harder to explain. Use two simulation settings to investigate them. **Standard** pauses between calls while preserving observation limits. **Privileged** allows inspection of simulator state and exploratory resets. Report these results separately from Realtime trials.
