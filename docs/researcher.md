# What happens when a handoff report goes missing?

A controls a single mock joint. At 4 ms the target reverses and B requests control. In both episodes the mock retires A’s generation. In the second episode the supervisor never receives that confirmation. Can B still start?

This two-condition fault study isolates a missing confirmation while keeping both actors on the same policy. To separate transfer cost from policy quality across three conditions (`stay`, `copy` and `switch`), see the [Python experiment guide](../README.md#run-a-python-experiment) and [Concepts and mental model](concepts.md#separating-handoff-cost-from-policy-quality).

## Run a matched pair

From the checkout, use `python -m pip install .` in a Python 3.14 environment or enter `pixi shell` after [setup](../README.md#check-the-handoff). This example needs only the Python mock.

```python
import json
from pathlib import Path

from cosi.experiments import Condition, Experiment, run, summarize

study = Experiment(
    policy="follow",
    conditions=(
        Condition("confirmed", successor="follow"),
        Condition("lost", successor="follow", drop_confirmation=True),
    ),
    vary=("drop_confirmation",),
)
result = run(study)
root = Path(result["directory"])
print(root, result["comparisons"]["lost-confirmed"])
assert result["comparisons"]["lost-confirmed"] == {"pairs": 1, "delta_rad": 0.5}
assert summarize(root) == result

for line in (root / "results.jsonl").read_text().splitlines():
    row = json.loads(line)
    print(row["condition"], row["handoff"], row["start_ids"], row["tracking_mae_rad"])
```

Both actors follow the same target. Only delivery of the confirmation changes.

| Condition | Handoff | Commands that started | Mean absolute error |
| --- | --- | --- | --- |
| confirmed | granted | 1 and 2 | 0.15 rad |
| lost | blocked | 1 | 0.65 rad |

The difference is +0.50 rad over one matched pair. The mock keeps A’s last setpoint as the target moves away. The score covers the entire 10 ms window, including time spent waiting. The scripted clock assigns 1 ms to each prediction. This example measures the effect of a missing report in a setpoint model. It cannot establish physical tracking performance or inference speed.

## Trace the result

In the lost episode, the observer saw retirement even though the supervisor had to refuse B. Compare the two records offline in the same Python session.

```python
from cosi.experiments.episode import read_episode

lost = read_episode(root / "episodes" / "ep-00000002")
print(lost.run.run_id, lost.run.plan_id)
assert lost.session == lost.history.config["session"]
print([event["event"] for event in lost.observer])
print([(row["operation"], row["outcome"]) for row in lost.history.events])
```

Look for `retired` in the observer reports and a refused grant in the decision journal. This blocked handoff still has enough evidence to score. If a start time is missing, inspect `tracking_gap` and the comparison’s pair count before interpreting the mean.

Keep the entire run directory together when sharing results. Two runs can both contain `ep-00000001` and have the same plan ID. Their run IDs distinguish them. If scoring reports inconsistent evidence, preserve the originals and check which run each file came from.

Next, [supply a custom policy](../README.md#run-a-python-experiment), [replay a decision](reference/command-lifecycle.md#offline-decision-replay) or [run the same pair through the agent CLI](agent.md).
