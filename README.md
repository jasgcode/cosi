# COSI

COSI is a Python package for studying how agents share a robot. It records who had control, which commands were approved and what the executor reported.

Suppose A has sent a command and B wants the arm. **B can take over only after the supervisor receives confirmation that A’s commands can no longer run.** If that report goes missing, B stays blocked. The [handoff tutorial](docs/researcher.md) shows how a single lost message changes the result.

[Documentation](https://jasgcode.github.io/cosi/) · [Getting started](docs/index.md) · [Architecture](docs/architecture.md) · [Contributing](CONTRIBUTING.md)

## Run a Python experiment

From this checkout, install the package in a Python 3.14 environment with `python -m pip install .`. The first example uses a scripted model of one joint. You can run it without ROS, Rust, a simulator or a robot.

```python
from cosi.experiments import run

result = run()
print(result["directory"])
print(result["conditions"]["stay"]["mae_rad"])
assert result["scored"] == 1
```

Expect a new directory under `cosi-runs/` and a mean tracking error of `0.325` radians. The score compares the last commanded angle with a moving target. The model does not simulate joint physics.

## Choose a workflow

| Goal | Start here |
| --- | --- |
| Compare two policies on the same task | [Python experiments](docs/python.md) |
| Plan and verify a scripted run from an agent | [Agent CLI](docs/agent.md) |
| Drive a simulated arm | [MuJoCo lockstep execution](packs/sim/README.md#lockstep-execution-in-mujoco) |
| Read robot joints, cameras or benchmark observations | [Choose a pack](docs/reference/pack-design.md) |
| Investigate a refusal or missing report | [Command lifecycle](docs/reference/command-lifecycle.md) |

The experiment runner uses Python or Rust mocks. MuJoCo runs through a separate pack. The physical UR7e and RealSense integrations are read-only. COSI provides no hard real-time guarantee.

## Check the handoff

Contributors can [set up Pixi, Rust and TLX](docs/reference/verification.md#check-the-handoff) and run `pixi run --locked just check`. See the [verification guide](CONTRIBUTING.md#run-the-verification-suite) for when to use each level and the [implementation guide](docs/implementation-decision-tree.md) for design decisions.
