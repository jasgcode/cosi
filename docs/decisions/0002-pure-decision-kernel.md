# 0002. Make decisions replayable

**Status** Implemented for [ownership handoff](../../src/cosi/kernel/step.py). The [journal](../reference/command-lifecycle.md#durable-decision-journal) records timed decisions. [Offline comparison](../reference/command-lifecycle.md#offline-decision-replay) checks persisted events and authorized commands.

## Decision

The kernel is a pure function. Given the same state, event, time, and configuration, the same build must return the same decision and next state. Ruff rule `TID251` in [pyproject.toml](../../pyproject.toml) enforces this boundary by banning direct use of clocks, random generators, SQLite, and sockets inside [src/cosi/kernel/](../../src/cosi/kernel/).

The handoff rule needs only the current state and one event. The caller supplies the chosen successor when it revokes the owner. The [tests](../../tests/kernel/test_handoff.py) pass immutable values to `step` and use the returned state for the next event.

The supervisor reads the clock and receives reports from the trial driver. It records the inputs and decision before dispatch. Offline replay feeds those inputs back to the kernel without sending commands to a pack.

## Why the clock is an input

Consider a different outcome for request 42. Its deadline is tick 100. At tick 99 the kernel approves it. The journal write finishes at 100, so the shell suppresses dispatch.

If replay reads the live clock at tick 150, the kernel rejects the same request. Replaying the recorded tick 99 reproduces the approval. The [lifecycle](../reference/command-lifecycle.md) keeps both events.

## Cost and test

Every input that affects a decision needs a stable representation. This adds storage and versioning work. Keep bulk sensor data outside the decision record when an immutable reference can recover the exact input.

Test replay with a different wall clock and no device connection. Compare decisions, reasons, and next states. A matching replay cannot establish whether the arm moved.
