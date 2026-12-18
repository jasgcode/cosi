# COSI architecture

Agent A submits request 42 while it controls an arm. The supervisor approves the request, but the message arrives after B takes control. Who can still prevent 42 from starting?

See [Concepts and mental model](concepts.md) for the evidence chain, timeouts, four axes and evaluation settings.

The supervisor can stop sending new work. The robot adapter, called the **pack**, can reject work already in transit. The [handoff model](../spec/Handoff.tla) explores what happens between revocation at the supervisor and invalidation at the pack. The [Python kernel](../src/cosi/kernel/step.py) implements the supervisor’s handoff decisions. The [in-memory supervisor](reference/command-lifecycle.md#in-memory-supervisor) owns one session’s decisions and evidence. The trial driver handles transport and controls which reports reach the supervisor. A Python or Rust process plays the mock pack (inline or paired with an independent Python controller), while [cosi-sim](../packs/sim/README.md#lockstep-execution-in-mujoco) drives lockstep MuJoCo position servos. An optional [SQLite journal](reference/command-lifecycle.md#durable-decision-journal) preserves decisions for inspection. [Offline replay](reference/command-lifecycle.md#offline-decision-replay) checks supervisor decisions against the recorded history. Physical robot motion drivers remain open.

## What v0 should do well

Give researchers a reliable account of who could act, which commands COSI approved or withheld, and what the executor actually reported. Preserve uncertainty when a report is missing. The supervisor makes no hard real-time guarantee. A late agent response can become stale before approval, and a synchronous write can consume the remaining execution window.

The supervisor owns event order. A [journal writer](reference/command-lifecycle.md#choosing-a-journal-writer) owns storage and write scheduling. SQLite is the included durable implementation. Time-critical execution and stopping stay with the pack and controller.

## One cell can serve several swarms

A **cell** groups resources that need a common order for competing requests. A commands an arm by joint angles. B requests control through a Cartesian interface. Both target the same arm, so one supervisor orders their claims. C can keep reading the camera under separate permission.

Each swarm can plan independently. The harness runs and scores the trial. Swarm membership alone grants no control over the robot.

### Research framework, COSI and packs

A research framework such as Ethogram owns the experiment loop. It chooses the task, policies, interventions, seeds and scoring rules. A notebook can do the same job. COSI has no dependency on either caller. The built-in tracking study is a reference use of the supervisor.

COSI owns resource identity, permission checks, command semantics and the record of decisions and reports. A pack binds those semantics to native interfaces. The lab supplies the scene, calibration and deployment configuration. Changing the model under study should not require a change to the supervisor.

For example, Ethogram can ask whether a policy reaches a goal. COSI records whether a target was allowed to run. The [simulation pack](../packs/sim/README.md) reports how long the input was applied and what the joints did. Only the study can decide whether that counts as success.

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
    B["Agent B"] -->|Cartesian request| Shell
    subgraph Supervisor["One Python supervisor per cell"]
        Shell[Shell] -->|State, event, time, configuration| Kernel[Decision kernel]
        Kernel -->|Decision and next state| Shell
        Shell -->|Record decision| Journal[(Journal)]
    end
    Shell -->|Dispatch after recheck| Pack
    subgraph Execution["Independent execution"]
        Pack["Robot pack"] -->|Eligible targets| Controller["Controller"]
    end
    Pack -->|Execution reports| Shell
    Journal -->|Recorded inputs| Replay[Offline replay]
```

- The [supervisor](decisions/0001-modular-monolith.md) orders requests and ownership changes. Its shell reads clocks, records decisions and communicates with the pack.
- The [kernel](decisions/0002-pure-decision-kernel.md) decides what the caller may do. Offline replay runs the same decision logic without contacting a device.
- The executor can refuse previously approved work. Only the supervisor can grant control. The [two mock executors](implementation-decision-tree.md#execution-protocol) run the same protocol in separate processes for comparison. Each trial uses one executor per resource. The [Realtime](decisions/0003-realtime-first.md) scheduler reads the host monotonic clock independently of the supervisor. Scripted tests still pass explicit times.
- The controller tracks targets. If it queues work internally, the pack needs a way to enforce the [start checks](reference/command-lifecycle.md#runtime-stages-and-open-boundaries) there.

## Execution modes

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
| [src/cosi/kernel/](../src/cosi/kernel/) | Pure handoff, resource, action, codec, authorization, and observation rules | Zero external imports; Ruff `TID251` bans clocks, random, SQLite, and sockets |
| [src/cosi/execution/](../src/cosi/execution/) | Mock packs, realtime scheduler, client, camera pools, streaming worker, and independent controller | Depends only on the kernel |
| [src/cosi/supervisor/](../src/cosi/supervisor/) | Session coordinator, actor clients, SQLite journal, grouped evidence, and offline replay | Depends on the kernel and execution layers |
| [src/cosi/experiments/](../src/cosi/experiments/) | Experiment planner, run identity, episode recorder, scorer, summarizer, and CLI | Public research API; optional YAML extra |
| [crates/](../crates/) | Rust mock executor and PyO3 camera buffer pool | Built on demand with Cargo; core Python wheel runs without Rust |
| [packs/](../packs/) | Optional UR7e, RealSense, simulation, Embodied First Exam, and RViz packs | Separate packages; core stays free of ROS 2 and simulator SDKs |
| [performance/](../performance/) | Local stress drivers, timing probes, and Scalene/Callgrind profiling scripts | Checkout only; excluded from the distributed wheel |
| [spec/](../spec/) and [tests/](../tests/) | TLA+/TLX handoff model, shared JSON fixtures, contract tests, and realtime fault tests | Model configs verified independently of Python |

## One action in two formats

The [command IR](../src/cosi/kernel/actions.py) describes one absolute joint target in radians with a bounded hold duration ([0004](decisions/0004-typed-action-ir.md)). The supervisor supplies a trusted, versioned `JointSpace` with the joint order, position limits, maximum hold, interface and expected subsystem. Give changed semantics a new space ID. The caller can reference that space but cannot redefine it.

The [codecs](../src/cosi/kernel/codecs.py) read and write a single numeric row or a named positions request. Each decoder keeps a read-only snapshot of the input values and returns the same immutable target for equivalent inputs. The snapshot preserves the original joint order. Encoding uses the target and the requested output order. See the [round trip](implementation-decision-tree.md#one-bounded-action).

The caller supplies the current cell and trusted space to `check_action`. It checks that the full space matches, resolves the control interface, verifies its resource and consults the current owner. Conversion alone conveys no authority.

## Software stack and language choices

COSI pins its core runtime to Python 3.14 via [Pixi](../pixi.toml) and `pyproject.toml`, keeping the core wheel dependency-free at runtime (`PyYAML` is optional under `cosi[yaml]`). Native Rust crates ([Cargo.toml](../Cargo.toml)) provide a second executor implementation and a PyO3 camera buffer pool for contract cross-checks and high-rate timing experiments.

- **Verification:** [TLX](../README.md#check-the-handoff) checks the TLA+ handoff model and six negative controls without a JVM; `pytest` and Hypothesis check shared fixtures and properties; Ruff, `ty`, Tach, `rustfmt`, and Clippy enforce style, types, and module boundaries.
- **When to adopt native code:** Keep policy adapters, supervisor logic, and experiment scoring in Python by default. Introduce Rust or C++ behind the pack or buffer contract only when uninstrumented measurements on the target workload show Python cannot meet a verified deadline, memory, or CPU target—and only after proving semantic agreement against the Python reference.

See the decision records for [one supervisor per cell](decisions/0001-modular-monolith.md), [replayable decisions](decisions/0002-pure-decision-kernel.md), [realtime evaluation](decisions/0003-realtime-first.md), [typed action IR](decisions/0004-typed-action-ir.md), and [observable evidence](decisions/0005-observable-evidence.md).

## What stays open

The current runtime handles single absolute joint targets, scalar and camera observation buffers, lockstep MuJoCo position servos, and read-only UR7e, RealSense, simulation, and exam packs. Several areas remain open design work:

- **Action and control extensions:** Multi-sample timed chunks and trajectories, Cartesian targets, and velocity or effort interfaces ([pack compatibility](reference/pack-design.md#check-compatibility)).
- **Live steering and GPU pipelines:** Mid-episode operator intent revisions alongside resource generations, and PyTorch/CUDA host-to-device staging that preserves camera slot leases until device transfers complete.
- **Physical execution and recovery:** Qualified ROS 2 and physical hardware motion packs, cross-crash restart reconciliation, authenticated non-local transport, and external harness or MCP adapters.

Reuse backend execution where it meets the contract. Keeping two mocks costs a second toolchain and two implementations of each rule. In return, the same trace can expose language-specific assumptions before timing comparisons. Use the [integration tree](implementation-decision-tree.md#choose-an-integration) and measurements under load before selecting a deployment runtime.
