# COSI

COSI explores how multiple agents can share one robot while the world keeps moving. If A loses control with a command still in flight, when can B take over?

**Timing limits.** COSI is a research supervisor. Its Realtime setting keeps the world clock running while agents think. Agent responses and SQLite writes can miss deadlines. A slow commit can also delay revocation. Keep time-critical control and stopping independent of the supervisor. See [how to choose a journal writer](docs/reference/command-lifecycle.md#choosing-a-journal-writer).

**[Documentation](https://jasgcode.github.io/cosi/)** · [Concepts](docs/concepts.md) · [Getting started](docs/index.md) · [Compare two handoffs](docs/researcher.md) · [Agent runbook](docs/agent.md) · [Packs](docs/reference/pack-design.md) · [Architecture](docs/architecture.md)

## Run a Python experiment

Install the local checkout with `python -m pip install .` in a Python 3.14 environment. The Python mock needs no third-party runtime packages. In a notebook, `from cosi.experiments import run` followed by `run()` creates and scores one attempt in a new directory under `cosi-runs/`.

To compare a policy with the baseline, pass a Python function. This example runs six scripted episodes. A tracks half the observed target. At the reversal A either stays, hands control to another actor using the same rule, or hands control to your function.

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
print(result["comparisons"]["switch-stay"])
assert result["comparisons"]["switch-stay"] == {"pairs": 2, "delta_rad": -0.09375}
assert summarize(result["directory"]) == result
```

The expected difference is −0.09375 radians across two matched scenarios. This checks a scripted setpoint task with a fixed 1 ms inference interval. The mock does not measure policy speed or physical tracking. See [plans, retries and offline analysis](docs/reference/command-lifecycle.md#experiment-manifests). The verification tools below are for contributors.

## Current capabilities

**Working today.** The [TLA+ model](spec/Handoff.tla) explores one handoff. The Python kernel [resolves each interface to a subsystem](src/cosi/kernel/resources.py), [decides who may take control](src/cosi/kernel/step.py) and enforces [observation requirements](src/cosi/kernel/observations.py) on policy snapshots. The [command IR](docs/implementation-decision-tree.md#one-bounded-action) translates a single absolute joint target between tensor-shaped lists and named positions. The [in-memory supervisor](docs/reference/command-lifecycle.md#in-memory-supervisor) orders requests, handles retries and checks dispatch. An optional [SQLite journal](docs/reference/command-lifecycle.md#durable-decision-journal) commits approvals before release and preserves unknown outcomes after a crash. [Sixteen scenarios](tests/fixtures/supervisor.json) exercise it against each mock executor, Python and Rust, in separate processes. [Fifteen execution cases](tests/fixtures/execution.json) compare every reply and each mock’s start history. [Fifteen bounds cases](tests/fixtures/bounds.json) check how long work may remain authorized and expose late finishes. The supervisor can [cancel one command](docs/reference/command-lifecycle.md#individual-cancellation) before it starts. Both mocks can also [interrupt a running hold](docs/reference/command-lifecycle.md#active-preemption) when enabled. An optional [local watchdog](docs/reference/command-lifecycle.md#local-watchdog) blocks new work when supervision expires. The [Realtime mock](docs/decisions/0003-realtime-first.md) also runs on its own clock through supervisor stalls. Both executors can delegate holds to a separate [Python controller mock](docs/reference/command-lifecycle.md#independent-controller) that keeps time during executor freezes. The [streaming experiment](docs/reference/observation-streaming.md) keeps collecting observations during inference and bounds command lifetime by input freshness. Optional packs add read-only [UR7e](packs/ur7e/README.md), [RealSense](packs/realsense/README.md), [simulation](packs/sim/README.md) and [Embodied First Exam](packs/efe/README.md) observations, an [RViz view](packs/rviz/README.md), and [lockstep MuJoCo position-servo execution](packs/sim/README.md#lockstep-execution-in-mujoco). Physical robot motion drivers remain open.

**Scientific episodes.** [Sixteen scripted trials](tests/fixtures/episodes.json) test the [episode recorder and scorer](docs/reference/command-lifecycle.md#scientific-episodes) on both executors. An attempt keeps its identity through a handoff and binds its journal and observer evidence to `run.json` via a SHA-256 session ID (`tests/contracts/test_integrity.py`). Tracking error includes time spent waiting, and missing evidence can leave one metric unknown while others remain usable.

Read the [architecture](docs/architecture.md) and [command lifecycle](docs/reference/command-lifecycle.md) for the design. Walk through the [first handoff](docs/implementation-decision-tree.md#start-with-the-handoff) and [resource identity](docs/implementation-decision-tree.md#resource-identity), or see [what comes next](docs/implementation-decision-tree.md#build-the-first-shared-robot-trial). See [Contributing](CONTRIBUTING.md) for the review workflow.

The installable Python package lives in [src/cosi/](src/cosi/). Use [cosi.experiments](src/cosi/experiments/) for research runs. The [performance/](performance/) directory holds development-only stress tests, timing probes and profiling tools.

## Check the handoff

Use Pixi and [TLX v0.3.0](https://github.com/tlaplus-x/tlx/releases/tag/v0.3.0) on Linux x86-64. Put the TLX executable on your PATH. The release archive is `tlx-x86_64-unknown-linux-gnu-v0.3.0.tar.gz`. Its SHA-256 is `02f8158864a0c9dd3796ba0d02ffbd37e46a3853830409ca76bb25212140c534`. The recipes verify the extracted binary separately. Install stable Rust with Cargo, Clippy and rustfmt for the full suite. TLX runs without a JVM.

Run the commands below from the repository root. Pixi supplies Python 3.14 and just. The [CI workflow](.github/workflows/check.yml) runs the same locked checks on pushes to main and pull requests.

```sh
pixi install --locked
pixi run --locked just check
```

The full check runs Ruff, ty, Tach, Rust checks, pytest with the Hypothesis CI profile, and TLX. See the [verification guide](CONTRIBUTING.md#run-the-verification-suite) for the rules and [model guide](spec/AGENTS.md) for the expected counterexamples.

| Command | Purpose |
| --- | --- |
| `pixi run --locked just quick` | Check the kernel, scripted execution on Python and Rust, policy, replay and experiment planning during local edits. |
| `pixi run --locked just format` | Sort imports and format Python and Rust files in place. |
| `pixi run --locked just lint` | Check formatting and lint rules without changing files. |
| `pixi run --locked just types` | Check source and tests with ty. |
| `pixi run --locked just boundaries` | Check Python module dependencies with Tach. |
| `pixi run --locked just rust` | Run rustfmt, Clippy and Rust unit tests. |
| `pixi run --locked just execution` | Replay the [protocol](docs/implementation-decision-tree.md#execution-protocol) and [execution limits](docs/reference/command-lifecycle.md#bounded-execution) against both processes. |
| `pixi run --locked just full-matrix` | Run all backend and camera combinations, including journal and supervisor scenarios that leave the executor idle. |
| `pixi run --locked just realtime` | Check independent starts, expiry, duplicates, retirement and stall accounting. |
| `pixi run --locked just replay path/to/trial.sqlite` | Check recorded decisions offline and report the first divergence. |
| `pixi run --locked just durable` | Compare memory, strict SQLite and [grouped evidence](docs/reference/command-lifecycle.md#grouped-evidence) on both live executors. |
| `pixi run --locked just storage --matrix --count 200` | Measure [approval latency under storage load](docs/decisions/0003-realtime-first.md#storage-load) on both live executors. |
| `pixi run --locked just stress` | Compare fixed holds and time reserves in the optional [load sweep](docs/decisions/0003-realtime-first.md#run-a-load-sweep) against Python and release Rust. |
| `pixi run --locked just test` | Run pytest including both executors. Append `tests/kernel -vv` for just the kernel without Cargo. |
| `pixi run --locked just verify-tlx` | Check the installed executable against the digest in the [justfile](justfile). |
| `pixi run --locked just model` | Check only the normal invariants. |
| `pixi run --locked just controller --mode freeze` | Suspend each executor while a separate controller enforces the command lifetime. |
| `pixi run --locked just controller --mode load --transport both --metrics` | [Compare inline execution, fresh sockets and session reuse](docs/decisions/0003-realtime-first.md#measure-connection-reuse). |
| `pixi run --locked just async-ipc --mode heartbeat` | [Compare synchronous and asynchronous IPC](docs/decisions/0003-realtime-first.md#test-the-ipc-worker) with delayed controller replies in Python and Rust. |
| `pixi run --locked just stream --rates 60 --costs 100` | [Compare four observation strategies](docs/reference/observation-streaming.md#compare-policies) against both executors. Add `--live` for wall-clock timing. |
| `pixi run --locked just camera --scene dual` | [Compare camera buffers](docs/reference/observation-streaming.md#camera-buffers) with copied and borrowed images in Python and Rust. |
| `pixi run --locked -e profile just camera-profile` | [Profile the four camera configurations](docs/reference/observation-streaming.md#compare-the-four-configurations) on identical images. |
| `pixi run --locked -e profile just profile` | [Profile both executors](CONTRIBUTING.md#profile-the-executors) with Scalene and Callgrind on one verified input trace. Optional. |
| `pixi run --locked just watchdog --mode stall` | Compare local watchdog responses to supervisor stalls in Python and release Rust. |
| `pixi run --locked just controls` | Verify the six expected counterexamples. |
| `pixi run --locked just docs-examples` | Run all executable Markdown examples and doctests. |
| `pixi run --locked just docs-check` | Run `docs-examples` and build the Starlight site with link validation. |
| `pixi run --locked just docs` | Build and preview the searchable documentation site at `http://127.0.0.1:8793/`. |

The [handoff model](spec/Handoff.tla) must satisfy the normal invariants and expose all six control cases. The full check exits 0 on success.

1. **Normal handoff.** A's request 42 is in flight when the supervisor can revoke A. After the pack invalidates A's generation, it rejects delayed arrivals and waits for any running work to end before reporting retirement. B needs the report confirming generation 8. A delayed report for 7 cannot authorize B or cancel a valid confirmation. TLX should find no violation of the [five invariants](spec/Handoff.cfg).
2. **Broken handoff.** [Disable the generation check](spec/HandoffBroken.cfg). Request 42 can start after the pack reports retirement. TLX must find a state where B owns the arm while A's request is running.
3. **Successful transfer.** Ask TLX to check the deliberately false claim that request 42 can never be rejected while B's request 43 has started. A counterexample shows the model permits a successful handoff. A design that blocks every request would fail this check.
4. **Lost report.** The third control asks TLX to disprove `NoLostReport`. Its counterexample shows that losing the report is possible. The normal invariant `GrantNeedsConfirmation` prevents granting B ownership without confirmation.
5. **Delivery during transfer.** After revocation but before the pack invalidates generation 7, TLX must find a state where request 42 is still in flight and can start on the next transition.
6. **Stale report.** TLX must find a path where the supervisor receives a report for 7, refuses B, receives confirmation for 8 and grants B’s fresh request. This is the fifth [shared case](tests/fixtures/handoff.json).
7. **Watchdog expiry.** TLX can expire supervision while generation 8 is installed and 42 is still running. After expiry neither command can start and the pack cannot issue a fresh confirmation.

To see the broken sequence, run the following from the repository root. The expected exit code is 12.

```sh
tlx check spec/Handoff.tla -config spec/HandoffBroken.cfg -workers 1 -interp
```

## Limits

The model covers one arm, one session, one transfer, one delayed request and at most one stale report. It assumes a trusted pack. Reports ahead of generation 8 and session changes are outside the model. Revocation at the supervisor and invalidation at the pack are separate events. Request 42 can still start between them. The model checks event ordering only. It has no clock, braking dynamics, retries or restart behavior. Physical timing requires separate measurement.
