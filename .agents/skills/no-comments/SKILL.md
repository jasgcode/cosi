---
name: no-comments
description: Remove comments that the code should express itself. Use after changing Python, Rust or TLA+ code and before asking for review.
---

# No comments

Check the comments and docstrings in your diff against `origin/main`. Check a whole file only when asked.

1. **List** every comment, docstring and lint suppression that the diff adds or changes.
2. **Keep** only these:
   - A contract that callers of a public API need.
   - A constraint set by something outside this repository, such as a library, platform or protocol. Confirm that it's still true.
   - An issue or RFC link that explains such a constraint.
   - A legal notice, or a directive a tool needs.
   - A suppression of a verified false positive or a style rule.
3. **Replace** each other comment that carries meaning. Rename, extract a function, add a type or write a test so the code says it. Move design reasons to the [guides](../../../CONTRIBUTING.md#documentation-ownership).
4. **Delete** the rest: narration, banners, commented-out code and workaround histories.
5. **Fix** the cause behind any suppression that hides a correctness or safety problem. If the fix is outside your change, leave the suppression and report it.

In `spec/`, keep the comments that explain what the model leaves out or makes false on purpose.

Done means every item from step 1 is kept for a listed reason, replaced or deleted, and `pixi run --locked just quick` passes. Report what you kept and why.
