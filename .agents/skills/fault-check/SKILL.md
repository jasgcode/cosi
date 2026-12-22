---
name: fault-check
description: Show that a test can fail by breaking the code in a scratch copy. Use when a new test passes on its first run or covers behavior that already works.
---

# Fault check

A test that has never failed proves little. Break a copy of the code and watch the test notice. Leave the real checkout unchanged.

1. **Copy** the working tree, including new files, from the repository root:

   ```sh
   repo=$PWD
   scratch=$(mktemp -d)
   git ls-files -z --cached --others --exclude-standard | xargs -0 cp -P --parents -t "$scratch"
   check() {
     pixi run --locked env -C "$scratch" PYTHONPATH="$scratch/src" \
       CARGO_TARGET_DIR="$scratch/target" python "$@"
   }
   ```

2. **Confirm the copy is in use.** The installed package points at the real checkout, so without `PYTHONPATH` you'd test unbroken code. This must print a path under `$scratch`:

   ```sh
   check -c 'import cosi.kernel.step as m; print(m.__file__)'
   ```

   For a pack or `cosi_perf`, add its folder to `PYTHONPATH` and check that module instead.

3. **Run the test unchanged.** It must pass:

   ```sh
   check -m pytest -q -p no:tach tests/path/to/test_file.py
   ```

4. **Break one rule** in `$scratch`, such as a boundary, a missing check or a wrong outcome. Run the test again. It must fail on an assertion about that rule. A syntax or import error doesn't count.
5. **Undo the fault** by copying the file from `$repo`, then repeat step 4 for each rule the test claims to cover.
6. **Delete** `$scratch`.

If a fault survives, strengthen the test and start again. Done means each claimed rule has a fault that the test caught. List the faults and results in the PR.
