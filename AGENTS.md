# COSI

COSI models how agents transfer control of a robot while time advances. State which event sequence your change should allow or prevent.

## Development

- Follow the [setup guide](README.md#check-the-handoff). Run `pixi install --locked` on a fresh checkout.
- Read [model rules](spec/AGENTS.md) before changing the handoff.
- Keep decisions pure. Pass state, time and events explicitly. Keep I/O in the shell.
- Distinguish authorization from execution and model results from physical measurements.
- Default to zero comments. Use clear names, types and tests. Apply `no-comments` or the [fallback rules](CONTRIBUTING.md#code-style).

## Review changes

- Follow the [jj workflow](CONTRIBUTING.md). Preserve others’ edits.
- Keep one behavior per PR. [Test first](CONTRIBUTING.md#test-a-behavior-change-first). Update docs.
- Run `pixi run --locked just check` before handoff.
- Get human approval for authority, timing guarantees, recovery or public contract changes.
- Push, publish or merge only with user authorization.
