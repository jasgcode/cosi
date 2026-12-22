# Contributing to COSI

Each pull request changes one behavior and includes its test and documentation. [Set up the tools](docs/reference/verification.md#check-the-handoff) once, then follow this guide.

## Test a behavior change first

1. **Agree on the outcome.** Name one case that must work and one that must be refused. For example, B takes over after a confirmed retirement and stays blocked if the report is lost.
2. **Write the smallest test that tells them apart.** Run it before you change the code. Check that it fails for the reason you expect.
3. **Make the change.** If the expectation turns out to be wrong, raise it for review before editing the test.
4. **Run the checks again.** Put the original failure, the final result and any limits in the PR.

If the behavior already works and you are only adding a test, break the code in a scratch copy and show that the test notices. The [fault-check steps](.agents/skills/fault-check/SKILL.md) show how.

Good places to add a case:

| Rule | Where |
| --- | --- |
| Handoff decision | [handoff.json](tests/fixtures/handoff.json) |
| Command lifecycle, on both executors | [execution.json](tests/fixtures/execution.json) |
| Time limit, on both executors | [bounds.json](tests/fixtures/bounds.json) |
| Order of events | [The handoff model](spec/AGENTS.md) |

Use a named example for a specific history and Hypothesis for a rule that must hold for every input. Save useful Hypothesis failures as named cases. Test exact times with a scripted clock.

## Run the verification suite

| Command | When |
| --- | --- |
| `pixi run --locked just quick` | While editing. |
| `pixi run --locked just check` | Before review. CI runs the same command. |
| `pixi run --locked just full-matrix` | After a backend or camera change. It runs pytest only, so run `check` too. |
| `pixi run --locked just docs-check` | After a guide or site change. |
| `pixi run --locked just format` | To fix formatting and import order. |

The [command reference](docs/reference/verification.md#command-reference) lists the rest. Treat stress results as local measurements. Keep machine names and timings out of the repository.

## Code style

- Write code that needs no comments. Use clear names, small functions and types.
- Keep a comment only for a public API contract, an outside constraint, an issue or RFC link, a legal notice or a tool directive.
- Suppress a lint rule only for a verified false positive or a style rule. Fix correctness and safety warnings.
- Follow the import layers in [tach.toml](tach.toml): kernel, execution, supervisor, experiments. Each layer can import only the ones before it.

## Agent skills

Shared skills for coding agents live in [.agents/skills/](.agents/skills/). `.claude/skills` links to the same folder. Keep each skill short and usable with only what's in this repository.

| Skill | Use it to |
| --- | --- |
| [no-comments](.agents/skills/no-comments/SKILL.md) | Remove comments the code should express itself. |
| [fault-check](.agents/skills/fault-check/SKILL.md) | Show that a new test can fail. |

## Documentation ownership

Update the guides your change affects in the same PR. Leave the others alone.

| When you change | Update |
| --- | --- |
| Installation or dependencies | [README](README.md) and [Getting started](docs/index.md) |
| Python API, scoring or evidence | [Python guide](docs/python.md), [matched study](docs/researcher.md) and [command lifecycle](docs/reference/command-lifecycle.md) |
| CLI flags, output or recovery | [Agent runbook](docs/agent.md) |
| Robot observations or capabilities | The pack's README and [pack design](docs/reference/pack-design.md) |
| Architecture or guarantees | [Architecture](docs/architecture.md) and its [decision record](docs/decisions/) |
| Milestones | [Implementation guide](docs/implementation-decision-tree.md) |

Write for someone new to the project. Say what to do and what they should see. Keep scripted, simulated and physical results distinct. Add new guides to [the site navigation](docs/site/pages.mjs) and new runnable examples to [check_examples.py](docs/check_examples.py).

To read the site locally, run `pixi run --locked just docs`. Use `just docs-dev` for live reload.

## Publish a change

Work on a short-lived branch and open one PR for each. Start from the published main with a clean checkout:

```sh
git fetch origin
git switch --no-track -c review/delivery origin/main
```

When the checks pass, commit and read the full diff:

```sh
git add --all
git commit -m "Exercise delayed delivery before invalidation"
git diff origin/main...HEAD
```

Once you're authorized to push, run `git push -u origin review/delivery` and open the PR. To address review comments, commit and push to the same branch. Give each person or agent working at the same time a separate checkout.

You can use another Git client if you prefer. For [jj](https://jj-vcs.github.io/jj/), run `jj git init --colocate .` once and give each PR its own bookmark.

## Review checklist

- [ ] The full diff contains one behavior and preserves other people's changes.
- [ ] The PR states the evidence, the untested cases and the remaining risks.
- [ ] Someone else has tried to break the claim, and the checks pass on the final revision.
- [ ] A person has approved any change to authority, timing guarantees, recovery or a public contract.

Squash merge after review.

## Maintain the toolchain

| Tool | How to upgrade |
| --- | --- |
| Python packages | Edit [pixi.toml](pixi.toml), run `pixi install` and review the [lockfile](pixi.lock). |
| Rust | Change the version in [rust-toolchain.toml](rust-toolchain.toml) and run `just rust`. |
| Rust crates | Review [Cargo.lock](Cargo.lock) with the change. |
| TLX | Update the version and archive checksum in the [setup guide](docs/reference/verification.md#check-the-handoff) and [CI](.github/workflows/check.yml), and the executable digest in the [justfile](justfile). Run `just controls`. |
