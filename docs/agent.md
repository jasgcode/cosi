# Run and verify a study as an agent

Use `cosi agent` to run the [two handoffs](researcher.md) with built-in policies. The CLI runs scripted mocks only. For your own policy function, use the [Python API](python.md). To change COSI itself, follow [AGENTS.md](../AGENTS.md).

## 1. Plan

[Install COSI](index.md) and activate its environment. Use a fresh directory and one writer per study.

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

After every command, require exit status 0 and JSON on stdout with `version == 1` and `ok == true`. Otherwise stop, keep stderr and report the failing step and its `error`.

**Done when** `manifest.json` matches the request and you have saved `plan_id` and `directory`. This example plans two episodes on the `python` backend and varies only `drop_confirmation`.

## 2. Run and summarize

In the same shell, run the plan. The second command rereads the saved evidence without running anything.

```bash
cosi agent run "$study"
cosi agent summarize "$study"
```

**Done when** both summaries agree. This example gives two scored episodes, one blocked handoff and one matched pair with `lost-confirmed.delta_rad` equal to 0.5.

## 3. Report

Include the plan ID, the `run_id` from `run.json`, the directory, planned and scored counts, termination counts, blocked handoffs, pair count and the difference in radians.

Keep the run directory until the researcher has the files.

## If something goes wrong

- **The run was interrupted.** Run the saved plan again. It starts only the assignments that have no attempt directory. Summarize to find incomplete attempts.
- **A score is missing.** Look up the episode in `results.jsonl` and report its `termination` and `tracking_gap`. Report the score as unknown, never as zero.
- **Summarizing fails.** Stop and keep the directory. An older `results.jsonl` may still be there, so don't report it as a fresh result.
- **You need a retry.** Use [Python retry](reference/command-lifecycle.md#experiment-manifests), which keeps the original attempt. If a setting changed, make a new plan.

## Check a pack

These tests use stand-ins for the hardware and simulators. For a live trial, record the runtime, model and clock separately. Put `pixi run --locked just test` before the path.

| Pack | Tests |
| --- | --- |
| [UR7e](../packs/ur7e/README.md) | `tests/contracts/test_ur7e.py` |
| [RealSense](../packs/realsense/README.md) | `tests/realtime/test_realsense.py` |
| [Simulated joints](../packs/sim/README.md) | `tests/contracts/test_sim_packs.py` |
| [MuJoCo lockstep](../packs/sim/README.md#lockstep-execution-in-mujoco) | `tests/contracts/test_mujoco.py` |
| [Embodied First Exam](../packs/efe/README.md) | `tests/contracts/test_efe.py` |
