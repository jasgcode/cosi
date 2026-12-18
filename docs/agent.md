# Run and verify a study as an agent

Use `cosi agent` for scripted studies with built-in policies. Use the [Python API](../README.md#run-a-python-experiment) for callbacks. To change COSI itself, follow [AGENTS.md](../AGENTS.md) and the [verification guide](../CONTRIBUTING.md#run-the-verification-suite).

For the [UR7e observation pack](../packs/ur7e/README.md), run `pixi run --locked just test tests/contracts/test_ur7e.py`. For [RealSense](../packs/realsense/README.md), run `pixi run --locked just test tests/realtime/test_realsense.py`. The CLI below uses scripted mocks only.

For [simulated joint positions](../packs/sim/README.md), [MuJoCo lockstep execution](../packs/sim/README.md#lockstep-execution-in-mujoco) or [Embodied First Exam](../packs/efe/README.md), run `pixi run --locked just test tests/contracts/test_sim_packs.py tests/contracts/test_mujoco.py tests/contracts/test_efe.py`. These tests use doubles. Record the runtime, model and clock separately for live trials.

## Plan before launching

From the repository root run `pixi install --locked` and enter `pixi shell`. An existing Python 3.14 environment with COSI installed also works. Use one writer per study. In Bash, create a fresh directory for the [matched handoff example](researcher.md).

```bash
study=$(mktemp -d) || exit 1
cosi agent plan - --out "$study" <<'JSON'
{
  "policy": "follow",
  "conditions": [
    {"name": "confirmed", "successor": "follow"},
    {"name": "lost", "successor": "follow", "drop_confirmation": true}
  ],
  "vary": ["drop_confirmation"]
}
JSON
```

Check exit status zero and parse stdout as JSON. Require `version == 1` and `ok == true` after each command. Stop on errors, missing JSON or unexpected versions. Preserve stderr and report the failing step and `error` when present.

Save the plan’s `plan_id` and `directory`. For this example expect backend `python`, two planned episodes and only `drop_confirmation` in `vary`. Check the frozen `manifest.json` against the request before execution.

## Run and inspect

In the same shell, check each response before continuing.

```bash
cosi agent run "$study"
cosi agent summarize "$study"
```

The second command reads existing evidence offline. Verify the two summaries agree. Report the plan ID, directory, planned and scored counts, termination counts, blocked handoffs, pair count and delta in radians. Expect two scored episodes, one blocked handoff and one matched pair with `lost-confirmed.delta_rad` equal to 0.5.

After execution, save the `run_id` from `run.json` alongside the plan ID. If rescoring fails, stop and preserve the directory. A previous `results.jsonl` can still exist after a failed check. Never report that export as a freshly verified result.

## Recover without overwriting evidence

- **Interrupted run.** Inspect `assignments.jsonl` and `episodes/`. Running the saved plan starts only assignments without attempt directories. Summarize to see incomplete attempts.
- **Missing score.** Inspect `results.jsonl` for `termination`, `tracking_gap` and the affected episode ID. Keep unknown values distinct from zero.
- **Retry.** Use [Python retry](reference/command-lifecycle.md#experiment-manifests) to preserve the original attempt. Changed settings require a fresh plan. Keep the run directory until the researcher has the artifacts.
