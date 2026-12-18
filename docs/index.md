# Getting started

COSI lets you study how agents share a robot. Run a scripted handoff, inspect who had control and compare what each agent actually did.

## Install COSI

Start with Git and Python 3.14. Clone the [COSI repository](https://github.com/jasgcode/cosi) and install the package in an isolated environment. If you already have a checkout, skip the first two commands and work from the project root.

```bash
git clone https://github.com/jasgcode/cosi.git
cd cosi
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

Already using Pixi? Run `pixi install --locked` and enter `pixi shell` instead. The Python mock runs without ROS, Rust or a robot.

## Run your first episode

Paste this into a Python session or notebook. An episode is one attempt at a task. By default, the same agent stays in control for the entire attempt.

```python
from cosi.experiments import run, summarize

result = run()
print(result["directory"])
print(result["scored"], result["conditions"]["stay"]["mae_rad"])
assert result["scored"] == 1
assert result["conditions"]["stay"]["mae_rad"] == 0.325
assert summarize(result["directory"]) == result
```

Expect a fresh directory under `cosi-runs/`, followed by `1 0.325`. One attempt scored a mean absolute tracking error of 0.325 radians. The mock compares the commanded setpoint with a moving target. It cannot measure physical arm motion.

## Read the evidence

Open the directory printed above. Calling `summarize` reads this evidence offline, so you can check the result without running the policy again.

| File | What it tells you |
| --- | --- |
| `manifest.json` | Which experiment and backend you planned |
| `assignments.jsonl` | Which conditions and scenarios were paired |
| `run.json` | Which execution of the plan produced these episodes |
| `episodes/` | What the supervisor decided and what the observer saw |
| `results.jsonl` | Which attempts scored and where evidence was missing |

## Try a handoff

What if the first agent stops but its confirmation never arrives? [Compare two handoffs](researcher.md) to see how that changes the score. You can also [bring your own policy](../README.md#run-a-python-experiment) or [run a study from an agent](agent.md).

For recorded observations, try the [read-only UR7e pack](../packs/ur7e/README.md). It runs separately from the scripted study. COSI provides no hard real-time guarantees.
