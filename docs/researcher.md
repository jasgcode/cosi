# Compare two handoffs

Agent A tracks a target with one mock joint. After 4 ms the target reverses and B asks to take over. Both agents use the same policy. What changes if the message confirming that A’s work has ended never reaches COSI?

The **supervisor** decides who may command the joint. The **pack** is the adapter that accepts or rejects commands at the point of execution. In both episodes the pack stops accepting A’s work and confirms that none is still running. Only one confirmation reaches the supervisor.

## Run a matched pair

[Install COSI](index.md) and run this in Python. A **condition** describes what changes between attempts. Here only `drop_confirmation` changes. COSI pairs attempts that use the same target motion so you can compare them directly.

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

rows = {}
for line in (root / "results.jsonl").read_text().splitlines():
    row = json.loads(line)
    rows[row["condition"]] = row
    print(row["condition"], row["handoff"], row["start_ids"], row["tracking_mae_rad"])
```

## Explain the score

| Condition | Handoff | Commands that started | Mean absolute error |
| --- | --- | --- | --- |
| confirmed | granted | 1 and 2 | 0.15 rad |
| lost | blocked | 1 | 0.65 rad |

The scorer samples the target and the last commanded angle once per millisecond for 10 ms. The angle used for scoring stays at the last command that started, even after its hold ends. This is a rule of the scripted task. A physical arm can continue moving.

| Time | Target | Confirmation received | Confirmation lost |
| --- | ---: | ---: | ---: |
| 0 ms | +0.5 | 0 | 0 |
| 1–3 ms | +0.5 | +0.5 | +0.5 |
| 4 ms | −0.5 | +0.5 | +0.5 |
| 5–9 ms | −0.5 | −0.5 | +0.5 |

All angles are in radians. Each prediction takes one scripted millisecond. Both episodes start with 0.5 rad of error. At the reversal, the difference between +0.5 and −0.5 is 1 rad.

- With confirmation, B’s command starts at 5 ms. Only one sample after the reversal has that error. The mean is `(0.5 + 1) / 10 = 0.15` rad.
- With the report lost, B stays blocked for all six samples after the reversal. The mean is `(0.5 + 6) / 10 = 0.65` rad.

The missing report added **0.50 rad** of mean error in this pair. A scored episode can still be a failed task.

## Trace the decision

The observer recorded what the pack did. The decision journal recorded what the supervisor knew. In the same Python session, find the lost episode by condition. Episode numbers can change when the study order changes.

```python
from cosi.experiments.episode import read_episode

lost = read_episode(root / "episodes" / rows["lost"]["episode_id"])
reports = [event["event"] for event in lost.observer]
decisions = [(row["operation"], row["outcome"]) for row in lost.history.events]
print(reports)
print(decisions)
assert lost.session == lost.history.config["session"]
assert "retired" in reports
assert ("grant", "refused") in decisions
assert rows["lost"]["start_ids"] == [1]
```

Both records are correct. The observer saw `retired`, but the supervisor never received it. The journal shows `("grant", "refused")`. Only command 1 started. Offline evidence can explain that refusal. It cannot grant B permission during the run.

Keep the whole run directory when sharing results. If a score is missing, inspect `tracking_gap` and the number of matched pairs before interpreting the comparison.

Next, [change the policy](python.md), [try this pair from the CLI](agent.md) or [trace a late command during a handoff](concepts.md).
