# Working on COSI

COSI studies how agents transfer control of a robot while time keeps advancing. This checkout contains an executable specification of one handoff. The first question for a change is **which sequence of events should become possible or impossible?**

## Write self-explanatory code

Default to zero comments. Before handing off code, apply the `no-comments` skill to the changed lines. If your agent cannot load it, use the same review rules below.

- Make intent clear through names, types, small functions and explicit control flow. If COSI's own behavior needs an explanation, simplify it. Capture invariants in types or tests.
- Remove narration, section banners, commented-out code and workaround histories. Put design rationale in the docs.
- Keep comments brief and limited to public API contracts, verified external constraints, essential issue or RFC links and required legal notices. Preserve necessary tool directives. Never suppress a correctness or safety diagnostic. Limit lint exceptions to confirmed false positives or style rules.

## Review changes

- Follow the [jj workflow](CONTRIBUTING.md). Start each independent change from current main on a short-lived branch or jj bookmark. Give concurrent writers separate worktrees. Preserve other people's edits.
- Keep one independently reviewable behavior per PR, including its tests and docs. Iterate with local commits. Update the same PR for review fixes. Identify any prerequisite PR.
- Inspect the full diff against the intended base and run `pixi run --locked just check`. Report the behavior change, evidence, remaining risks and anything untested.
- Ask an independent reviewer to try to break the claim. Address findings and rerun checks on the final revision. Get human approval for changes to authority, timing guarantees, recovery or public contracts.
- Push, publish PRs and merge only within the user's authorization. Default to squash merging after approval and passing checks.

## Run the current stack

Work from the repository root on Linux x86-64. Pixi installs the locked environment, including Python 3.14 and the `just` task runner. Install the native TLX binary separately on `PATH` using the [release and checksum in the README](README.md#check-the-handoff). Keep local and CI verification Java-free.

| When | Command | What it checks |
| --- | --- | --- |
| Fresh checkout | `pixi install --locked` | Reproduces the environment from `pixi.lock` and flags a stale lock. |
| Setup failure | `pixi run --locked just verify-tlx` | Checks the installed executable against the digest in the [justfile](justfile). The README digest covers the compressed archive. |
| Editing a rule | `pixi run --locked just model` | Explores reachable states and checks the normal invariants. |
| Changing a test or investigating an unexpected pass | `pixi run --locked just controls` | Verifies that the model can expose a broken handoff, allow a successful one and lose a report. |
| Before handing off a change | `pixi run --locked just check` | Runs the model and all three controls. Expect exit code 0. |

For an intentional dependency change, edit [pixi.toml](pixi.toml), run `pixi install` and review the generated lockfile diff. For a TLX upgrade, update the README, CI archive pin and justfile executable digest together, then rerun the controls. Keep shared commands in the justfile.

## Change the handoff model

1. Write the expected event order and observable outcome. A's request 42 may already be in flight. Revoking A at the supervisor and invalidating its ownership generation at the robot adapter (the pack) are separate events. Preserve the gap so TLX can explore delayed delivery.
2. Express state, transitions and invariants in [TLA+](spec/Handoff.tla). TLX searches the finite model for a counterexample, an event sequence that breaks a stated rule. Keep the [normal](spec/Handoff.cfg) and [deliberately broken](spec/HandoffBroken.cfg) configurations aligned except for the generation check.
3. Run the focused recipe, then the full check. If a property fails, inspect the first transition that breaks it. Report the configuration, property and shortest useful event sequence. The [README](README.md#check-the-handoff) shows how to print the broken trace.

**Interpret the controls carefully.** Direct TLX runs for these controls should exit 12 and name the expected violated invariant. The recipe checks both and returns success.

- `NoOldWorkAfterGrant` must fail with generation checking disabled. A delayed request can run while B owns the arm.
- `NoSuccessfulHandoff` is deliberately false in the normal model. Its counterexample shows that the pack can reject 42 and start B's request 43. This catches a model that blocks every transfer.

- `NoLostReport` must fail in the normal model so the missing-confirmation case stays reachable.

A passing check covers the modeled event orders. It establishes no real-time deadline or physical stopping guarantee. When reporting results, separate model findings from measurements on an implementation.

## Planned runtime and tools

These are design choices for future work. The current checkout has no Python supervisor implementation or robot driver. The [CI workflow](.github/workflows/check.yml) runs the same locked checks on pushes to main and pull requests.

- **Typed Python 3.14 supervisor.** Keep the decision function pure with explicit state, time and events. The shell handles clocks, storage and dispatch. Map policy tensors and supported native inputs to a typed command representation while preserving the original input.
- **Mock first.** Exercise handoffs with a separately advancing mock. Keep ROS 2 and simulator dependencies in backend packs. The controller owns fast tracking. Measure observation age at application and time from revocation to the last old effect under load.
- **Implementation checks.** Turn model counterexamples into pytest regression cases. Use Hypothesis for generated event sequences, Ruff for formatting and linting, ty for type checking and Tach for import boundaries. Add these checks to the shared recipes as the corresponding code lands.

Keep the README focused on running the project and this guide focused on agent decisions. Update existing Markdown in place when tooling or behavior changes. Use relative links and keep generated environments and search output out of Git.
