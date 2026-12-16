# COSI

State which handoff sequence your change allows or prevents.

## Development

- [Set up](README.md#check-the-handoff) with `pixi install --locked`.
- Read [model rules](spec/AGENTS.md) before changing handoffs.
- Keep decisions pure. Pass state, time and events explicitly. Keep I/O in the shell.
- Distinguish authorization from execution and model results from physical measurements.
- Default to zero comments. Use `no-comments` or [fallback rules](CONTRIBUTING.md#code-style).

## Verification

- Run `pixi run --locked just quick` during edits.
- Run `pixi run --locked just check` before every handoff and in CI.
- Also run `pixi run --locked just full-matrix` for backend or camera changes. It expands pytest coverage only.

## Review

- Follow the [jj workflow](CONTRIBUTING.md). Preserve others’ edits.
- One behavior per PR. [Test first](CONTRIBUTING.md#test-a-behavior-change-first). Update docs.
- Get human approval for authority, timing guarantees, recovery or public contract changes.
- Push, publish or merge only with user authorization.
