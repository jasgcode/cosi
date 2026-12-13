# Review a COSI change

Start with the [handoff check](README.md#check-the-handoff). GitHub reviews one behavior at a time. Keep the implementation, tests and documentation together. Git clients work directly. For jj, use a colocated checkout and a short-lived bookmark per PR.

Use the [implementation decision tree](docs/implementation-decision-tree.md) to choose the next rule, example, or test.

## Test a behavior change first

Use the [engineering task form](https://github.com/jasgcode/cosi/issues/new?template=engineering-task.yml) or describe the same cases in the task. A separate issue is optional.

1. Agree on an allowed case, a forbidden case and the observable result. For example, B can take ownership after confirmed retirement and stays blocked if the report is lost.
2. Write the smallest test or model check that distinguishes those outcomes. Run it before implementing the change. Confirm it fails for the expected reason. Fix setup errors separately.
3. Implement the change while keeping the agreed expectations fixed. If a requirement turns out to be wrong, surface it for review before changing the test. For an existing guarantee, demonstrate that the check catches a deliberate fault in a scratch copy.
4. Rerun the focused test and `pixi run --locked just check`. Include the original failure, final result and any limits in the PR. A passing model check covers only the modeled events.

For documentation or configuration changes, validate the affected links, examples or workflow directly. Keep the full check passing.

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
- Ask an independent reviewer to try to break the claim. Address findings in the same PR and rerun the checks on the final revision.
- Obtain human approval for changes to authority, timing guarantees, recovery or public contracts. Default to squash merging after review and passing checks. Confirm authorization before pushing, opening a PR or merging.

## Code style

Apply the `no-comments` skill to changed code before handoff. If unavailable, apply these rules during review.

- Start with zero comments. Use descriptive names, small functions and explicit control flow. Express invariants in types or tests.
- Simplify surprising behavior that COSI controls. Remove narration, banners, commented-out code and workaround histories. Keep design rationale in the docs.
- Limit comments to brief public API contracts, verified external constraints, essential issue or RFC links and required legal notices. Preserve necessary tool directives.
- Limit lint suppressions to verified false positives or style rules. Never suppress correctness or safety diagnostics.

## Maintain the toolchain

Keep shared commands in the [justfile](justfile). For dependency changes, edit [pixi.toml](pixi.toml), run `pixi install` and review the [lockfile](pixi.lock) diff. For a native TLX upgrade, update the archive version and checksum in the [README](README.md#check-the-handoff) and [CI workflow](.github/workflows/check.yml) together with the executable digest in the justfile. Keep verification Java-free and rerun all three controls.

Update existing Markdown in place when behavior or tooling changes. Use relative links. Keep generated environments and model search output out of Git.

## Planned runtime

The checkout currently models a handoff. Add implementation checks as each component lands.

- **Supervisor.** Use typed Python 3.14. Pass state, time and events to a pure decision function. The shell reads clocks, writes storage and dispatches commands. Preserve native inputs and policy tensors when converting them to typed commands.
- **Mock first.** Exercise handoffs with a mock that keeps advancing when the supervisor stalls. Measure observation age at application and time from revocation to the last old effect under load. Keep ROS 2 and simulators in backend packs. The controller handles fast tracking.
- **Verification.** Convert model counterexamples into pytest regression cases. Use Hypothesis for generated histories, Ruff for formatting and linting, ty for types and Tach for module boundaries. Add each to the shared recipes with the code it checks.
