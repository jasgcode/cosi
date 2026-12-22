# COSI

COSI decides which agent may command a robot. B gets control only after the pack confirms that A's commands can no longer run.

## Pick your task

- **Run or inspect a study.** Follow the [agent runbook](docs/agent.md).
- **Change code.** Follow the steps below.
- **Change a handoff rule or `spec/`.** Read the [model rules](spec/AGENTS.md) first.
- **Change `docs/site/`.** Read the [site rules](docs/site/AGENTS.md) first.

## Change code

1. State the handoff that must be allowed and the one that must be forbidden.
2. Write the test and [see it fail](CONTRIBUTING.md#test-a-behavior-change-first) for the expected reason.
3. Implement. Run `pixi run --locked just quick` as you edit.
4. Update the [affected guides](CONTRIBUTING.md#documentation-ownership) and run any example you changed.
5. Run `pixi run --locked just check`. Add `just full-matrix` for backend or camera changes and `just docs-check` for guide changes.

Done means those checks pass and you have reported anything untested. For setup, see [developer commands](docs/reference/verification.md#check-the-handoff).

## Rules

- Keep the kernel pure. Pass state, time and events in. Keep I/O in the shell.
- Report authorization, execution and physical motion as separate facts. Label model results as model results.
- Write code that needs no comments. Run the [no-comments](.agents/skills/no-comments/SKILL.md) skill before review.
- If a new test passes on its first run, use the [fault-check](.agents/skills/fault-check/SKILL.md) skill.
- Put one behavior in each PR. Follow [the publishing steps](CONTRIBUTING.md#publish-a-change) and preserve others' edits.
- Use Git, or jj if the checkout has a `.jj/` directory. Use one client at a time.

## Ask a human first

- Before changing authority, timing guarantees, recovery or a public contract.
- Before pushing, publishing or merging.
