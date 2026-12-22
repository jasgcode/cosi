# Getting started with COSI

COSI helps you study what happens when two agents share a robot. Its **supervisor** decides who may act. The next agent waits until the supervisor hears that the previous agent’s work has ended and its late commands will be rejected.

You can try this on a laptop with Python. You don't need a robot.

## Install COSI

You need Git and Python 3.14 on Linux or macOS. If you already have a checkout, skip the first two commands.

```bash
git clone https://github.com/jasgcode/cosi.git
cd cosi
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

If you use Pixi on Linux x86-64, run `pixi install --locked` and `pixi shell` from the checkout instead.

## Check your installation

Run this in Python. One agent keeps control and follows a moving target, commanding half the target angle.

```python
from cosi.experiments import run, summarize

result = run()
print(result["directory"])
print(result["scored"], result["conditions"]["stay"]["mae_rad"])
assert result["scored"] == 1
assert result["conditions"]["stay"]["mae_rad"] == 0.325
assert summarize(result["directory"]) == result
```

You should see a directory under `cosi-runs/`, then `1 0.325`. One **episode**, or attempt at the task, was scored. On average the joint was 0.325 radians away from the target. Lower is better. This is a scripted model with no physics.

## Compare two handoffs

[Run the matched pair](researcher.md) next. Losing one message raises the average error from 0.15 to 0.65 radians, even though both agents use the same policy. The guide shows you why.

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
