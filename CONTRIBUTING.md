# Review a COSI change

Start with the [handoff check](README.md#check-the-handoff). GitHub reviews one behavior at a time. Keep the implementation, tests and documentation together. Git clients work directly. For jj, use a colocated checkout and a short-lived bookmark per PR.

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

When authorized to publish, repeat the push without `--dry-run`, then open the PR against main. Review the [agent rules](AGENTS.md#review-changes) before handoff.

## Respond to review

Check `jj log` first. From an empty change directly above the review bookmark, edit the files, run the checks, then run `jj commit -m "Address delivery review"`. Move the bookmark with `jj bookmark move review/delivery --to @-`. Inspect the full diff again and push the same bookmark when authorized.

After a squash merge, fetch origin and start the next change from `main@origin`. Keep the old changes until you confirm the merged result. For concurrent work give each writer a separate checkout. Use one version control client at a time in each checkout.
