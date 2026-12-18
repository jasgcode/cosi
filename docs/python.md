# Compare policies in Python

Does a new policy improve tracking enough to justify handing over control? Run the same two target changes under three conditions. Six episodes let you separate the effect of handing off from the effect of changing the policy.

[Install COSI](index.md) first. This example uses the built-in single-joint task. To apply commands in a physics simulation, use the [MuJoCo pack](../packs/sim/README.md#lockstep-execution-in-mujoco).

## Run a Python experiment

The first agent uses the built-in `half` policy. It commands half the observed target angle. At the reversal, `stay` keeps the first agent, `copy` transfers control to another agent using `half`, and `switch` transfers control to your function.

The function receives one frame. Here `frame.value` is the **target** in radians. Return one absolute joint angle between −1 and 1 radians. The example follows the target exactly.

```python
from cosi.experiments import Condition, Experiment, Scenario, run, summarize


def follow(frame):
    return frame.value


study = Experiment(
    scenarios=(Scenario("left"), Scenario("right", amplitude_rad=-0.25)),
    conditions=(
        Condition("stay"),
        Condition("copy", successor="half"),
        Condition("switch", successor="lab-v1"),
    ),
    vary=("successor",),
)
result = run(study, policies={"lab-v1": follow})
print(result["directory"])
print(result["comparisons"])
assert result["comparisons"]["copy-stay"] == {"pairs": 2, "delta_rad": 0.0}
assert result["comparisons"]["switch-copy"] == {"pairs": 2, "delta_rad": -0.09375}
assert result["comparisons"]["switch-stay"] == {"pairs": 2, "delta_rad": -0.09375}
assert summarize(result["directory"]) == result
```

## Read the differences

Each comparison subtracts the second condition’s mean absolute tracking error from the first, using only complete pairs. A negative value means the first condition tracked better.

| Comparison | Mean difference | What changed |
| --- | ---: | --- |
| `copy-stay` | 0 rad | Switching agents alone had no effect with the default zero handoff delay. |
| `switch-copy` | −0.09375 rad | With a handoff in both cases, following the full target reduced error. |
| `switch-stay` | −0.09375 rad | The improvement also held against keeping the original agent. |

Check `pairs` before interpreting a difference. Each comparison here has two pairs, one per scenario. If a pair is missing, inspect `tracking_gap` in `results.jsonl`. The script assigns 1 ms to each prediction, so these figures tell you nothing about inference speed.

## Add a 2 ms handoff delay

Keep the original run as a baseline. In the same Python session, create a second study that adds a delay to both handoffs. The default episode lasts 10 ms and the target reverses at 4 ms.

```python
from dataclasses import replace

delayed = replace(
    study,
    conditions=tuple(
        replace(c, delay_ms=2) if c.successor else c for c in study.conditions
    ),
    vary=("successor", "delay_ms"),
)
later = run(delayed, policies={"lab-v1": follow})
delta = later["comparisons"]["switch-stay"]
print(delta["pairs"], round(delta["delta_rad"], 5))
assert delta["pairs"] == 2 and round(delta["delta_rad"], 5) == 0.01875
```

Expect `2 0.01875`. The sign flipped. The new policy still beats the copy, but waiting two extra milliseconds makes switching worse than keeping the original agent on these two scenarios.

## Use your own policy

Update the expected numbers when you change the policy or task.
- To try another policy, replace `follow` and give it a new name in both `successor` and `policies`. Keep the function stateless. COSI saves the policy name, so keep the matching code and weights with your study.
- To rerun the analysis, pass the printed run directory to `summarize`. It reads saved evidence without calling the policy. For interrupted runs and retries, see [experiment manifests](reference/command-lifecycle.md#experiment-manifests).

The runner accepts `backend="python"` by default or [a compiled Rust mock](reference/command-lifecycle.md#experiment-manifests). Both use the same scripted clock. For a different failure mode, [drop the handoff confirmation](researcher.md) while keeping the policy fixed.
