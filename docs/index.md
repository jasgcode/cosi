# Getting started with COSI

COSI helps you study what happens when two agents share a robot. In the first example, a Python script tracks one moving target. In the [handoff experiment](researcher.md), a second agent tries to take over while the target changes direction.

The **supervisor** decides who may act. It blocks the next agent until it receives confirmation that the previous agent’s work has ended and late commands will be rejected. You can test this with a laptop and Python.

## Install COSI

On Linux or macOS, start with Git and Python 3.14. Clone the [COSI repository](https://github.com/jasgcode/cosi) and install the package in an isolated environment. If you already have a checkout, skip the first two commands and work from the project root.

```bash
git clone https://github.com/jasgcode/cosi.git
cd cosi
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

On Linux x86-64, you can use Pixi from the checkout. Run `pixi install --locked` and enter `pixi shell` instead. The Python mock runs without ROS, Rust or a robot.

## Check your installation

Run this in Python from a writable directory. An **episode** is one attempt at the task. The default policy keeps control throughout this episode and commands half the target angle.

```python
from cosi.experiments import run, summarize

result = run()
print(result["directory"])
print(result["scored"], result["conditions"]["stay"]["mae_rad"])
assert result["scored"] == 1
assert result["conditions"]["stay"]["mae_rad"] == 0.325
assert summarize(result["directory"]) == result
```

Expect a directory under `cosi-runs/` followed by `1 0.325`. One episode produced a score. The mock joint tracked the moving target with a mean absolute error of 0.325 radians. Lower is better. This scripted model has no physics, and the score includes time spent waiting for a command to start.

## Compare two handoffs

[Run the matched pair](researcher.md) in the same Python environment. You’ll see how losing one message changes the mean error from 0.15 to 0.65 radians, even though both agents use the same policy. The guide shows how to trace that difference back to a refused request.

## Find your results

`summarize` reads the saved run without invoking the policy again. Keep these files together when sharing a study.

| File | What it tells you |
| --- | --- |
| `manifest.json` | Which experiment and backend you planned |
| `assignments.jsonl` | Which conditions and scenarios were paired |
| `run.json` | Which execution of the plan produced these episodes |
| `episodes/` | What the supervisor decided and what the observer saw |
| `results.jsonl` | Which attempts scored and where evidence was missing |

## Choose your next step

| I want to… | Guide |
| --- | --- |
| Test my own policy in the scripted task | [Compare policies in Python](python.md) |
| Have a coding agent plan and check a run | [Agent CLI](agent.md) |
| Understand why an approved command might never start | [How handoffs work](concepts.md) |
| Read sensors or step a simulated arm | [Choose a pack](reference/pack-design.md) |
| Change COSI itself | [Contributing](../CONTRIBUTING.md) |

The built-in experiment uses a Python or Rust mock. MuJoCo runs through its own pack. The hardware packs read observations and provide no physical motion control.
