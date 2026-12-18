# COSI architecture

A research loop chooses a target. COSI decides whether the caller can use the arm. The pack checks the command again before it reaches the controller. These decisions happen at different times, so an approved command can still expire or lose permission.

## Research framework, COSI and packs

| Component | Responsibility in a reaching task |
| --- | --- |
| Research framework or notebook | Choose policies and seeds. Request an action. Decide how close the arm must get to count as success. |
| COSI supervisor | Order requests, check permissions and record decisions and incoming reports. |
| Execution pack | Map the target to native inputs, enforce its lifetime and report what ran. |
| Lab deployment | Supply the robot or scene, joint names, limits and calibration. |

A framework such as Ethogram could own the research loop. COSI has no dependency on it. The [built-in tracking task](python.md) is one example of a loop. The [MuJoCo comparison](../packs/sim/README.md#run-the-ur7e-twin-comparison) is another. A new study can change the scoring rule without changing the supervisor.

## One cell can serve several swarms

A **cell** groups resources whose competing requests need a common order. A **session** keeps the resource map and ownership history for one run of that supervisor. Several teams of agents can plan independently and submit requests to the same supervisor. A team’s membership gives it no control rights.

For example, two interfaces that move the same arm must share one owner. A third agent can read a camera under separate permission. The current supervisor handles one controlled subsystem per session. The following table illustrates how to group interfaces. Only absolute joint targets currently have an execution path.

### Resource identity

The [resource map](../src/cosi/kernel/resources.py) fixes each interface’s subsystem and access mode for one session. The cell keeps one ownership state per controlled subsystem and separate reader permissions. An agent names an interface. The supervisor looks up the resource. A bare resource name has no special meaning as an interface.

| Interface | Subsystem | Permission checked |
| --- | --- | --- |
| `joint_position`, `cartesian_pose` | Arm | Current arm owner |
| `gripper_position` | Gripper | Current gripper owner |
| `wrist_rgb` | Camera | Authorized camera reader |

This trades joint-level concurrency for a single handoff rule across control modes. Configuration must group competing interfaces correctly. The kernel cannot infer physical overlap or grant multiple resources atomically. The [worked example](implementation-decision-tree.md#resource-identity) shows how to route an event.

## How a command reaches the arm

```mermaid
flowchart TD
    A["Agent A"] -->|Joint request| Shell
    B["Agent B"] -->|Request control| Shell
    subgraph Supervisor["One Python supervisor per cell"]
        Shell[Shell] -->|State, event, time, configuration| Kernel[Decision kernel]
        Kernel -->|Decision and next state| Shell
        Shell -->|Record decision| Journal[(Optional journal)]
    end
    Shell -->|Dispatch after recheck| Pack
    subgraph Execution["Independent execution"]
        Pack["Robot pack"] -->|Eligible targets| Controller["Controller"]
    end
    Pack -->|Execution reports| Shell
    Journal -->|Recorded inputs| Replay[Offline replay]
```

- The [supervisor](decisions/0001-modular-monolith.md) orders requests and ownership changes. The shell is the part of the supervisor that reads the clock and records decisions. A trusted driver sends commands to the pack and returns reports.
- The [kernel](decisions/0002-pure-decision-kernel.md) decides what the caller may do. Offline replay runs the same decision logic without contacting a device.
- The executor can refuse previously approved work. Only the supervisor can grant control. The [two mock executors](implementation-decision-tree.md#execution-protocol) run the same protocol in separate processes for comparison. Each trial uses one executor per resource. The [Realtime](decisions/0003-realtime-first.md) scheduler reads the host monotonic clock independently of the supervisor. Scripted tests still pass explicit times.
- The controller tracks targets. If it queues work internally, the pack needs a way to enforce the [start checks](reference/command-lifecycle.md#runtime-stages-and-open-boundaries) there.

## Execution modes

Use the scripted mocks to reproduce an exact sequence. Use a live mock to measure how much time passes during inference or a journal write. The supervisor provides no hard timing guarantee. Time-critical stopping belongs with the controller.

| Mode | Clock source | Isolation | Where used |
| --- | --- | --- | --- |
| Scripted mocks (Python and Rust) | Explicit `now_ns` / `advance` | Child process over JSON lines | [Execution protocol](reference/command-lifecycle.md#scripted-execution-protocol), [bounds](reference/command-lifecycle.md#bounded-execution), and [experiments](reference/command-lifecycle.md#experiment-manifests) |
| Realtime inline mocks (Python and Rust) | Host monotonic clock | Child process scheduler thread | [Realtime execution](reference/command-lifecycle.md#realtime-execution) and [local watchdog](reference/command-lifecycle.md#local-watchdog) |
| Realtime + independent controller | Host monotonic clock + Linux `timerfd` | Separate controller process over Unix socket | [Independent controller](reference/command-lifecycle.md#independent-controller) (fresh, persistent, or async IPC) |
| Lockstep MuJoCo (`cosi-sim`) | Physics timestep (`tick()`) | `Plant` subprocess or test double | [MuJoCo lockstep execution](../packs/sim/README.md#lockstep-execution-in-mujoco) |

## Repository and module boundaries

One repository holds the core Python package, Rust crates, optional robot packs, formal model, performance harnesses, and documentation without Git submodules. [Tach](../tach.toml) enforces the Python import hierarchy at CI time, while process boundaries isolate executors, controllers, and simulator plants at runtime.

```mermaid
flowchart LR
    K["Kernel<br/>(pure rules)"]
    E["Execution<br/>(mocks and pools)"] -->|depends on| K
    S["Supervisor<br/>(session and journal)"] -->|depends on| E
    S -->|depends on| K
    X["Experiments<br/>(plans and scoring)"] -->|depends on| S
    X -->|depends on| E
    X -->|depends on| K
    P["cosi_perf<br/>(local benchmarks)"] -->|depends on| S
    P -->|depends on| E
    P -->|depends on| K
```

| Directory | Owns | Boundary |
| --- | --- | --- |
| [src/cosi/kernel/](../src/cosi/kernel/) | Pure handoff, resource, action, codec, authorization, and observation rules | Pure decision rules. Ruff `TID251` bans clocks, random, SQLite, and sockets |
| [src/cosi/execution/](../src/cosi/execution/) | Mock packs, realtime scheduler, client, camera pools, streaming worker, and independent controller | Depends only on the kernel |
| [src/cosi/supervisor/](../src/cosi/supervisor/) | Session coordinator, actor clients, SQLite journal, grouped evidence, and offline replay | Depends on the kernel and execution layers |
| [src/cosi/experiments/](../src/cosi/experiments/) | Experiment planner, run identity, episode recorder, scorer, summarizer, and CLI | Public research API. Optional YAML extra |
| [crates/](../crates/) | Rust mock executor and PyO3 camera buffer pool | Built on demand with Cargo. The core Python wheel runs without Rust |
| [packs/](../packs/) | Optional UR7e, RealSense, simulation, Embodied First Exam, and RViz packs | Separate packages. The core stays free of ROS 2 and simulator SDKs |
| [performance/](../performance/) | Local stress drivers, timing probes, and Scalene/Callgrind profiling scripts | Checkout only. Excluded from the distributed wheel |
| [spec/](../spec/) and [tests/](../tests/) | TLA+/TLX handoff model, shared JSON fixtures, contract tests, and realtime fault tests | Model configs verified independently of Python |

## One action in two formats

The [command intermediate representation](../src/cosi/kernel/actions.py), or IR, describes one absolute joint target in radians with a bounded hold duration ([0004](decisions/0004-typed-action-ir.md)). The supervisor supplies a trusted, versioned `JointSpace` with the joint order, position limits, maximum hold, interface and expected subsystem. Give changed semantics a new space ID. The caller can reference that space but cannot redefine it.

The [codecs](../src/cosi/kernel/codecs.py) read and write a single numeric row or a named positions request. Each decoder keeps a read-only snapshot of the input values and returns the same immutable target for equivalent inputs. The snapshot preserves the original joint order. Encoding uses the target and the requested output order. See the [round trip](implementation-decision-tree.md#one-bounded-action).

The caller supplies the current cell and trusted space to `check_action`. It checks that the full space matches, resolves the control interface, verifies its resource and consults the current owner. Conversion alone conveys no authority.

## Software stack and language choices

COSI pins its core runtime to Python 3.14 via [Pixi](../pixi.toml) and `pyproject.toml`, keeping the core wheel dependency-free at runtime (`PyYAML` is optional under `cosi[yaml]`). Native Rust crates ([Cargo.toml](../Cargo.toml)) provide a second executor implementation and a PyO3 camera buffer pool for contract cross-checks and high-rate timing experiments.

[Developer checks](reference/verification.md) cover the handoff model, Python and Rust behavior, and import boundaries. Keep a Python reference when adding native code. Compare the same workload and verify that both paths give the same result before assessing speed.

See the decision records for [one supervisor per cell](decisions/0001-modular-monolith.md), [replayable decisions](decisions/0002-pure-decision-kernel.md), [realtime evaluation](decisions/0003-realtime-first.md), [typed action IR](decisions/0004-typed-action-ir.md), and [observable evidence](decisions/0005-observable-evidence.md).

## What stays open

- Multi-sample trajectories, Cartesian targets, velocity and effort control need their own [command semantics](reference/pack-design.md#check-compatibility).
- GPU image transfers need a way to keep camera buffers valid until a transfer finishes.
- Physical motion, authenticated remote transport and recovery after a crash require separate validation.

Reuse backend execution where it meets the contract. Keeping two mocks costs a second toolchain and two implementations of each rule. In return, the same trace can expose language-specific assumptions before timing comparisons. Use the [integration tree](implementation-decision-tree.md#choose-an-integration) and measurements under load before selecting a deployment runtime.
