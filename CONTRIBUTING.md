# Review a COSI change

Start with the [handoff check](docs/reference/verification.md#check-the-handoff). GitHub reviews one behavior at a time. Keep the implementation, tests and documentation together. Git clients work directly. For jj, use a colocated checkout and a short-lived bookmark per PR.

Use the [implementation decision tree](docs/implementation-decision-tree.md) to choose the next rule, example, or test.

## Test a behavior change first

Use the [engineering task form](https://github.com/jasgcode/cosi/issues/new?template=engineering-task.yml) or describe the same cases in the task. A separate issue is optional.

1. Agree on an allowed case, a forbidden case and the observable result. For example, B can take ownership after confirmed retirement and stays blocked if the report is lost.
2. Write the smallest test or model check that distinguishes those outcomes. Run it before implementing the change. Confirm it fails for the expected reason. Fix setup errors separately.
3. Implement the change while keeping the agreed expectations fixed. If a requirement turns out to be wrong, surface it for review before changing the test. For an existing guarantee, demonstrate that the check catches a deliberate fault in a scratch copy.
4. Rerun the focused test and `pixi run --locked just check`. Include the original failure, final result and any limits in the PR. A passing model check covers only the modeled events.

For documentation or configuration changes, validate the affected links, examples or workflow directly. Keep the full check passing.

## Run the verification suite

| Command | When to use it |
| --- | --- |
| `pixi run --locked just quick` | During local edits. Runs the kernel, scripted execution and bounds on both executors, controller rules, policy, replay, experiment planning, model configuration and package checks. Cargo builds the mock executor on first use. |
| `pixi run --locked just check` | Before handoff and in CI. Runs static checks, Rust checks, the routine pytest suite including live timing cases, TLX and its negative controls. |
| `pixi run --locked just full-matrix` | When checking combinations across backends or camera modes. Expands pytest coverage only. Run `just check` separately for the other checks. |

The checks read the source without rewriting it. Run `pixi run --locked just format` to sort imports and format Python and Rust files.

### Ruff and ty

[The Python configuration](pyproject.toml) targets Python 3.14. Ruff formats with four spaces, double quotes and an 88-column target. It can leave a long line intact. For example, Ruff turns `expired=now_ns>=deadline_ns` into `expired = now_ns >= deadline_ns`.

The choice of `>=` belongs in a boundary test. Formatting cannot decide when permission expires.

| Check | What fails |
| --- | --- |
| `just lint` | Formatting drift, unsorted or unused imports, common mistakes such as mutable defaults, outdated Python syntax and unused suppressions. Selected annotation rules cover regular parameters and public and private function returns. |
| Kernel lint rule `TID251` | Direct use of selected clocks, random values, SQLite or sockets under `src/cosi/kernel/`. Pass recorded inputs from the shell. Review other side effects separately. |
| `just types` | ty errors and warnings in `src`, `performance`, `packs` and `tests`. For example, a string passed to an integer parameter fails. External data still needs runtime validation. |

### Execution boundary

Run `pixi run --locked just boundaries`. [Tach](tach.toml) permits execution code to import the kernel. The [supervisor](src/cosi/supervisor/session.py) can import both execution and kernel modules. Neither can import the supervisor. The kernel cannot import the client or pack. The installed `cosi.experiments` module owns the public study, episode and scoring interfaces. Include type-only imports and remove unused permissions.

Tach checks the core, performance tools and the optional [UR7e](packs/ur7e/), [RealSense](packs/realsense/), [simulation](packs/sim/) and [exam](packs/efe/) packages. Package boundaries use `tach check-external` because the adapter has its own distribution. The `yaml` import is optional through the `cosi[yaml]` extra and excluded from the external check. The editable install exposes [cosi_perf](performance/cosi_perf/) from `performance/` for stress tests, timing probes and profiling. It can import the kernel, execution and supervisor modules. Tach rejects imports from `src/cosi/` into `cosi_perf`. Only `cosi` ships in the wheel. Run the performance recipes from the repository root. Shared test setup lives in [shared.py](performance/cosi_perf/shared.py).

Run `pixi run --locked just execution` with [rustup](https://rustup.rs/) installed. pytest builds the Rust executable with the locked Cargo dependencies and starts a fresh pair of processes per scenario. Add a shared trace in [execution.json](tests/fixtures/execution.json) for a new lifecycle rule or [bounds.json](tests/fixtures/bounds.json) for an execution limit. Each bounds step contains the clock in nanoseconds, operation, command overrides and expected event. Assert the expected replies and actual starts independently of agreement between languages. Run `pixi run --locked just rust` for rustfmt, Clippy and Rust unit tests. Review [Cargo.lock](Cargo.lock) with any crate dependency change.

Run `pixi run --locked just realtime` to check both processes during supervisor silence. The [16 independent controller cases](tests/realtime/test_controller.py) share the same pytest fixtures for Python and Rust. Run them with `pixi run --locked just test tests/realtime/test_controller.py` on Linux with local Unix sockets and process suspension available. Keep exact equality tests on scripted time. Treat [stress measurements](docs/decisions/0003-realtime-first.md#run-a-load-sweep) as local experiments. Keep machine names, results and CPU numbers out of the repository. No throughput threshold gates CI.

### pytest and Hypothesis

The Python tests cover the typed package, TLX configuration and the kernel’s [handoff](tests/kernel/test_handoff.py), [resource](tests/kernel/test_resources.py) and [command conversion](tests/kernel/test_actions.py) rules. Run `pixi run --locked just test tests/kernel` for kernel tests alone. To replay a single fixture, use `pixi run --locked just test -k stale_confirmation`.

pytest imports the installed package and discovers tests under `tests/`. A missing Hypothesis plugin, unknown marker, invalid setting, empty parameter set, unexpected pass of an expected failure, or warning fails the run.

Routine checks run supervisor and journal cases on both executors when the scenario exercises pack behavior. Cases limited to opening and inspecting an idle pack run on Python. Camera cases that never acquire pixels use a single read mode on both pools. Run `pixi run --locked just full-matrix` to exercise every combination. Append test paths as for `just test`.

Use pytest examples for specific histories. Use Hypothesis to vary inputs around a rule that must always hold. The handoff property varies the starting generation and the number of early grant attempts. Each refusal must preserve the pending transfer. A fresh request after confirmation must succeed. The lost-report case stays separate. The resource property puts two subsystems at the same generation and varies which one confirms first. Only that subsystem can transfer.

The action property varies joint order, positions and hold duration. Check the values under each joint name before decoding the output again. Two converters that both ignore joint order can produce the original vector while sending the wrong target to every joint. Run `pixi run --locked just test tests/kernel/test_actions.py -vv` to see the fifteen shared cases and the additional checks.

`just check` selects Hypothesis's built-in `ci` profile for repeatable generation. `just test` follows the environment profile, normally with a local example database. Use `just test --hypothesis-profile=ci --hypothesis-show-statistics` inside Pixi to inspect generation. Save useful minimized failures as named regression cases. Measure real deadlines with a separate workload.

### TLX

The [model check](docs/reference/verification.md#check-the-handoff) explores possible event orders. The controls require particular counterexamples so a model that silently drops a critical case fails the suite. The [configuration tests](tests/test_model_configs.py) require all five handoff invariants and check that the broken case changes only generation enforcement.

If a control fails, inspect the named property and trace first. Keep the model and controls independent of the Python runtime.

## Profile the executors

Use the optional profile environment when a repeatable workload points to CPU cost in the executor. The default environment and `just check` do not run profilers. From the repository root, run the normal stress workload first, then profile a fixed trace.

```sh
pixi run --locked just stream --live --rates 60 --costs 100
pixi run --locked -e profile just profile
```

The second command installs the locked profiling tools on demand and builds the Rust executor in release mode. The [replay](performance/cosi_perf/profile_replay.py) generates one session and 19,999 commands with a 1 ms hold on a scripted clock. It feeds the same request file to the Python and Rust executors, then repeats under [Scalene](https://github.com/plasma-umass/scalene) and [Callgrind](https://valgrind.org/docs/manual/cl-manual.html). Each pass must produce the expected 59,998 replies in order. The trace exercises the JSON protocol over redirected files. It excludes live IPC, camera capture and inference.

Open the printed directory under `target/profiles/`. Each run gets a fresh directory. Keep reports local because they can include source and paths.

| Report | Question |
| --- | --- |
| `scalene.txt` and `scalene.json` | Which lines account for Python, native and system time in the Python executor? This recipe samples CPU only. |
| `callgrind.txt` and `callgrind.out` | Which functions execute the most instructions in the Rust executor? Some Linux distributions require matching libc debug symbols for Valgrind. |

Use each report to choose a change within that implementation. CPU samples and instruction counts have different units. Rerun the original workload **without instrumentation** to compare latency, refusals and missed deadlines. Inspect the default package list when updating the shared Pixi solve group.

## Start from a published main

For a fresh clone use `jj git clone https://github.com/jasgcode/cosi.git`. In an existing Git checkout without jj, run `jj git init --colocate .` once. Check your author identity with `jj config get user.name` and `jj config get user.email`. Set either missing value with `jj config set --repo` and the key and value.

Run these commands inside the checkout. Start with a clean working copy. Replace the example bookmark with your own.

```sh
jj status
jj git fetch --remote origin
jj new main@origin
```

Edit the files. In jj, `@` is the working change and `@-` is its parent. Check the diff, finish the change and point the review bookmark at it.

```sh
jj diff
pixi run --locked just check
jj commit -m "Exercise delayed delivery before invalidation"
jj bookmark create review/delivery -r @-
jj diff --from main@origin --to review/delivery
jj git push --bookmark review/delivery --dry-run
```

When authorized to publish, repeat the push without `--dry-run`, then open the PR against main. Complete the [review checklist](#review-checklist) before handoff.

## Respond to review

Check `jj log` first. From an empty change directly above the review bookmark, edit the files, run the checks, then run `jj commit -m "Address delivery review"`. Move the bookmark with `jj bookmark move review/delivery --to @-`. Inspect the full diff again and push the same bookmark when authorized.

After a squash merge, fetch origin and start the next change from `main@origin`. Keep the old changes until you confirm the merged result. For concurrent work give each writer a separate checkout. Use one version control client at a time in each checkout.

## Review checklist

- Keep independent work on separate short-lived branches or bookmarks. Link prerequisite PRs. Preserve other contributors’ changes.
- Review the full diff against its intended base. Report the behavior change, evidence, untested cases and remaining risks.
- Identify the [affected guides](#documentation-ownership) and verified examples, or explain why the guides still apply.
- Ask an independent reviewer to try to break the claim. Address findings in the same PR and rerun the checks on the final revision.
- Obtain human approval for changes to authority, timing guarantees, recovery or public contracts. Default to squash merging after review and passing checks. Confirm authorization before pushing, opening a PR or merging.

## Documentation ownership

The author of a behavior change updates the affected guides in the same change. Explain what a researcher or agent should do differently and how to check the result. Leave unrelated pages alone. For an internal refactor, a short explanation in the PR is enough if usage and guarantees stay the same.

| When you change | Review and update |
| --- | --- |
| Installation or dependencies | [Getting started](docs/index.md) and the [README](README.md) |
| Python API, scoring or evidence | [Python example](docs/python.md#run-a-python-experiment), [matched study](docs/researcher.md) and [reference](docs/reference/command-lifecycle.md) |
| CLI flags, output or recovery | [Agent runbook](docs/agent.md) |
| Robot observations or capabilities | The pack README and [pack design](docs/reference/pack-design.md) |
| Architecture or guarantees | [Architecture](docs/architecture.md) and the relevant [decision record](docs/decisions/) |
| Milestones or integration status | [Implementation decision tree](docs/implementation-decision-tree.md) |

Run changed examples and report the result or any untested prerequisites. Keep claims about scripted, simulated and physical results distinct.

## Documentation checks

Run `pixi run --locked just docs-examples` for example or API changes. It uses the Python environment alone. The [checks](docs/check_examples.py) run selected Markdown blocks in temporary directories, including the agent CLI and recorded UR7e replay. Add new runnable examples there and assert an observable result. Review the commands before running examples from an unfamiliar branch. Keep live hardware and installation steps manual.

Run `pixi run --locked just docs-check` for guide or site changes. It also builds Starlight and checks links. Both commands stay separate from `quick`, `check` and `full-matrix`.

Pull requests touching the guides or site get a preview build without publishing. Changes to Python or pack code also exercise the examples without requiring a site build. On `main`, the [Pages workflow](.github/workflows/pages.yml) requires the examples and site build to pass before deploying.

## Code style

Apply the `no-comments` skill to changed code before handoff. If unavailable, apply these rules during review.

- Start with zero comments. Use descriptive names, small functions and explicit control flow. Express invariants in types or tests.
- Simplify surprising behavior that COSI controls. Remove narration, banners, commented-out code and workaround histories. Keep design rationale in the docs.
- Limit comments to brief public API contracts, verified external constraints, essential issue or RFC links and required legal notices. Preserve necessary tool directives.
- Limit lint suppressions to verified false positives or style rules. Never suppress correctness or safety diagnostics.

## Build the documentation site

Edit the [getting started guide](docs/index.md) or the relevant package guide directly. [Astro Starlight](https://starlight.astro.build/) reads the same Markdown as GitHub. Add new guides to [the navigation](docs/site/pages.mjs). Keep the first heading as the title and use repository-relative links.

From the repository root, choose one command. Pixi supplies Node 24 separately on demand. The first run installs the locked site dependencies in `docs/site/`.

| Command | Purpose |
| --- | --- |
| `pixi run --locked just docs` | Build and read the searchable site at `http://127.0.0.1:8793/`. |
| `pixi run --locked just docs-dev` | Preview edits with live reload. Full-text search needs a built site. |
| `pixi run --locked just docs-build` | Validate links and write the static site to `docs/site/dist/`. |

Stop a foreground server with Ctrl+C. Astro can start in the background for coding agents. Stop that preview with `pixi exec -s nodejs=24 -- npm --prefix docs/site run preview -- stop` or substitute `dev` for the editing server.

Check changed examples against the local package. Site checks are separate from the runtime verification suite. The recipes serve locally without publishing. Changes to the guides or site on `main` trigger the [Pages workflow](.github/workflows/pages.yml). It builds the [public manual](https://jasgcode.github.io/cosi/) with `COSI_DOCS_URL=https://jasgcode.github.io/cosi/` and deploys only `docs/site/dist/`.

## Maintain the toolchain

Keep shared commands in the [justfile](justfile). For dependency changes, edit [pixi.toml](pixi.toml), run `pixi install` and review the [lockfile](pixi.lock) diff. To upgrade Rust, change the version in [rust-toolchain.toml](rust-toolchain.toml) and run `just rust`. For a native TLX upgrade, update the archive version and checksum in the [developer commands](docs/reference/verification.md#check-the-handoff) and [CI workflow](.github/workflows/check.yml) together with the executable digest in the justfile. Keep verification Java-free and rerun all six controls.

Update existing Markdown in place when behavior or tooling changes. Use relative links. Keep generated environments and model search output out of Git.

## Planned runtime

Follow the [implementation sequence](docs/implementation-decision-tree.md#build-the-first-shared-robot-trial) after the first handoff tests. Use typed Python 3.14 for the supervisor. Pass state, event, time and configuration to the pure kernel. Keep clocks, storage and dispatch in the shell.

Use model counterexamples as regression tests. Use the [integration tree](docs/implementation-decision-tree.md#choose-an-integration) before adding a backend or native dependency. Keep ROS 2 and simulators in packs.
