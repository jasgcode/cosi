# COSI

COSI is a Python package for studying how agents share a robot. It records who had control, which commands were approved and what the robot side reported.

Suppose agent A has sent a command and agent B wants the arm. **B can take over only after COSI receives confirmation that A’s commands can no longer run.** If that message is lost, B stays blocked.

## Try it

You need Python 3.14. You don't need a robot, a simulator, ROS or Rust.

```sh
git clone https://github.com/jasgcode/cosi.git
cd cosi
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

Then run this in Python:

```python
from cosi.experiments import run

result = run()
print(result["directory"])
print(result["conditions"]["stay"]["mae_rad"])
assert result["scored"] == 1
```

You should see a new folder under `cosi-runs/` and an average tracking error of `0.325` radians. This first example is a scripted model of one joint, with no physics.

## Where to go next

| I want to… | Read |
| --- | --- |
| See what one lost message does | [Compare two handoffs](docs/researcher.md) |
| Understand the idea | [How handoffs work](docs/concepts.md) |
| Test my own policy | [Compare policies in Python](docs/python.md) |
| Use a simulator, camera or robot arm | [Choose a pack](docs/reference/pack-design.md) |
| Change COSI | [Contributing](CONTRIBUTING.md) |

The same guides are on the [documentation site](https://jasgcode.github.io/cosi/).

**Coding agents:** start with [AGENTS.md](AGENTS.md).

## What COSI doesn't do

- It doesn't move a physical robot. The UR7e and RealSense packs only read data.
- It doesn't guarantee hard real-time deadlines.
