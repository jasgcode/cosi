# COSI

State the allowed or forbidden handoff.

For experiments, follow the [runbook](docs/agent.md).

## Development

- [Set up](README.md#check-the-handoff) with `pixi install --locked`.
- Read [model rules](spec/AGENTS.md) before changing handoffs.
- Keep decisions pure. Pass state, time and events explicitly. Keep I/O in the shell.
- Distinguish authorization from execution and model results from physical measurements.
- Default to zero comments. Use `no-comments` or [fallback rules](CONTRIBUTING.md#code-style).

## Verification

- Run `pixi run --locked just quick` during edits.
- Run `pixi run --locked just check` before handoff and in CI.
- Backend or camera changes require `pixi run --locked just full-matrix` (pytest only).

## Review

- Follow the [jj workflow](CONTRIBUTING.md). Preserve others’ edits.
- One behavior per PR. [Test first](CONTRIBUTING.md#test-a-behavior-change-first). Update relevant Markdown. Skip `docs/site/` unless changing the site.
- Get human approval for authority, timing guarantees, recovery or public contract changes.
- Push, publish or merge only with user authorization.
