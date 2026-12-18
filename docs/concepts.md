# Concepts and mental model

Imagine watching a robot try to stand a bottle upright. The agent reports “done,” yet the camera shows the bottle still lying on its side. Did the agent ask for the wrong move? Did a format conversion change the target? Did COSI refuse it, or did the command expire in transit? Did the robot reach the requested position and knock the bottle over afterward?

**COSI lets an investigator work backward from an observation to the decision that led to it.** On the way forward, it decides which requests may reach an actuator while the world keeps moving. On the way back, it keeps intent, authorization, execution, and observation separate—recording `unknown` whenever evidence is missing.

## Evidence chain across a trial

A single pass/fail flag hides where a robotics trial broke down. COSI keeps each layer’s attestation distinct so a failure or disagreement points to a specific boundary.

| Question | Evidence recorded | Who attests to it |
| --- | --- | --- |
| What was intended? | Policy name, task assignment, or agent action | Experiment harness or agent |
| What was requested? | Original request alongside its decoded target | Client adapter and codecs |
| What was allowed? | Approval or refusal with reason, timestamp, and generation | Supervisor and decision kernel |
| What ran? | Dispatch, receipt, start, completion, preemption, or overrun | Robot pack and controller |
| What happened? | Joint states, camera frames, or final observation | Independent observer |
| Was that a success? | Task grade computed over the scoring window | Experiment harness or scorer |

If a controller starts a command whose receipt or start report never reaches the supervisor, the supervisor’s view stays `unknown` while an independent observer can still record what ran. See [0005. Separate decisions, execution and scores](decisions/0005-observable-evidence.md).

## Core concepts

A **cell** groups the robot interfaces whose competing requests need one shared decision order. For example, one agent may command an arm by joint angles while another sends Cartesian poses. Because both move the same motors, one cell supervisor arbitrates their claims, while a third agent can keep reading a camera under separate permission.

Each period of control over a resource carries a **generation** number. During a handoff from A to B, the supervisor revokes A and pauses new approvals until the robot adapter—called a **pack**—confirms that A’s old generation has retired and any in-flight work has ended.

Inside the supervisor, a pure **decision kernel** takes the current state, incoming event, time, and configuration and returns a decision and next state without touching clocks, files, or sockets. The surrounding **shell** reads the monotonic clock, writes approvals to an optional **decision journal** before releasing them, and rechecks time and authority before dispatch. Because decisions depend only on recorded inputs, **offline replay** can check whether the same build reaches the exact same decisions even after the robot has moved.

```mermaid
flowchart TB
    E["Experiment and episode"] -->|opens session| S["Supervisor"]
    S -->|consults| K["Decision kernel"]
    S -->|commits before release| J[("Decision journal")]
    S -->|dispatches authorized command| P["Robot pack"]
    P -->|applies bounded hold| C["Controller or plant"]
    P -.->|execution reports| S
    O["Independent observer"] -.->|measurements and starts| E
    J -.->|recorded history| R["Offline replay and rescore"]
    E -.-> R
```

| Concept | Role in plain terms | Where to inspect it |
| --- | --- | --- |
| **Cell and resource map** | Maps interfaces (like joint or Cartesian control) to physical subsystems and separates control ownership from read-only observers. | [resources.py](../src/cosi/kernel/resources.py) |
| **Ownership and generation** | Holds the current owner or pauses control mid-handoff until the pack confirms retirement of the old generation. | [step.py](../src/cosi/kernel/step.py) |
| **Decision kernel** | Pure validation for access, handoffs, bounded targets, execution windows, and observation freshness. | [src/cosi/kernel/](../src/cosi/kernel/) |
| **Supervisor and shell** | Single-threaded session owner that timestamps events, records decisions, rechecks dispatch, and classifies reports. | [session.py](../src/cosi/supervisor/session.py) |
| **Decision journal** | Optional SQLite log (or custom writer) that persists approvals before release so crashes and decisions can be audited offline. | [journal.py](../src/cosi/supervisor/journal.py), [replay.py](../src/cosi/supervisor/replay.py) |
| **Pack and controller** | Enforces generation fencing, expiry, and duplicates at the robot boundary, optionally backed by a separate timer or simulator plant. | [pack.py](../src/cosi/execution/pack.py), [cosi-executor](../crates/cosi-executor/src/lib.rs), [packs/](../packs/) |
| **Experiment and episode** | Freezes paired conditions before a run, binds each episode’s files to one run identity, and scores evidence offline. | [manifest.py](../src/cosi/experiments/manifest.py), [identity.py](../src/cosi/experiments/identity.py), [episode.py](../src/cosi/experiments/episode.py) |

## Follow one command through the system

```mermaid
sequenceDiagram
    participant A as Agent or policy
    participant S as Supervisor and kernel
    participant J as Decision journal
    participant P as Robot pack
    participant C as Controller
    A->>S: Submit bounded target or proposal
    S->>S: Check caller, generation, freshness, and limits
    alt Refused or expired
        S-->>J: Record refusal
        S-->>A: Return refusal reason
    else Approved
        S->>J: Commit approval before release
        S->>S: Recheck ownership, generation, and clock
        alt Became stale during commit
            S-->>J: Record suppression
        else Still authorized
            S->>P: Send authorized command
            P->>P: Check generation, expiry, and duplicates
            P->>C: Apply bounded hold
            P-->>S: Receipt, start, and terminal report
        end
    end
```

Approval, durable commit, dispatch release, pack receipt, start, and completion are all separate events. Even after a command leaves the supervisor, revoking the owner and retiring its generation can block a late arrival from starting once a successor takes over.

## Three time scales and four timeouts

A shared robot cell spans three very different speeds:

1. **Agent and policy reasoning** takes tens to thousands of milliseconds to choose an action from recent observations.
2. **Supervisor ordering and persistence** takes microseconds to a few milliseconds to arbitrate requests and commit decisions.
3. **Controller and actuator loops** hold targets and enforce limits on sub-millisecond to millisecond boundaries independently of slow callers.

Because those time scales interact, COSI separates four mechanisms that are often collapsed into the single word “timeout”:

| Mechanism | Question it answers | Details |
| --- | --- | --- |
| **Command expiry and horizon** | Is this specific command still fresh enough to start? | [Bounded execution](reference/command-lifecycle.md#bounded-execution) |
| **Hold duration and reserve** | How long may an accepted target keep acting, and how much timing headroom must remain before it starts? | [Execution time reserve](reference/command-lifecycle.md#execution-time-reserve) |
| **Observation freshness and skew** | How old and how synchronized are the inputs behind a policy proposal? | [Follow a frame](reference/observation-streaming.md#follow-a-frame) |
| **Local watchdog and heartbeat** | Has the supervisor stopped making progress? | [Local watchdog](reference/command-lifecycle.md#local-watchdog) |

Hierarchical lease trees and delegated child budgets remain future extensions; today each controlled resource has one active owner and generation per transfer period.

## Four orthogonal axes of control

To compare policies and robots fairly, COSI keeps four choices independent so changing one does not silently change the others:

| Axis | Question | Supported today |
| --- | --- | --- |
| **Control type** | What produced the decision (policy, skill, script, direct call)? | Built-in scripts or custom Python policy callbacks in [cosi.experiments](../src/cosi/experiments/). |
| **Action representation** | What do the numbers mean? | One bounded absolute joint target in radians via tensor-row or named-joint inputs ([0004](decisions/0004-typed-action-ir.md)). |
| **Execution model** | How much work does one submission authorize? | One bounded hold per command (with optional reserve, cancellation, and mock preemption). Multi-sample chunks stay open. |
| **Backend** | Where does the command take effect? | Python and Rust mocks, an independent Python controller, lockstep MuJoCo (`cosi-sim`), plus read-only UR7e, RealSense, simulation, and EFE packs. |

## Three evaluation settings

COSI distinguishes three ways of running an experiment so researchers can separate timing effects from policy quality and observability limits:

| Setting | World clock during thinking | Observations and resets | Where COSI uses it |
| --- | --- | --- | --- |
| **Realtime** (primary) | Advances independently while policies run and the supervisor writes. | Declared observation channels only; no unrecorded resets. | Realtime Python/Rust executors ([0003](decisions/0003-realtime-first.md)), independent controller, streaming/camera trials, and `setting="realtime"` in [Embodied First Exam](../packs/efe/README.md). |
| **Standard** | Pauses between calls until a decision arrives. | Declared observations and a fixed reset budget. | Scripted protocol/episode baselines, lockstep MuJoCo ([sim pack](../packs/sim/README.md#lockstep-execution-in-mujoco)), and `setting="standard"` in [Embodied First Exam](../packs/efe/README.md). |
| **Privileged** | Experimenter controls stepping and resets. | Full simulator state for diagnostics, separate from clean evaluation. | Simulator diagnosis in external harnesses (never reported as supervisor-mediated runtime performance). |

Scripted clocks make exact race conditions reproducible, while Realtime runs reveal how inference time, communication delay, and storage commits eat into the available execution window.

## Separating handoff cost from policy quality

Suppose a study asks whether switching from policy A to policy B at a target reversal improves tracking once the wait for handoff is counted. Comparing A alone directly against A handing off to B mixes two effects: the pause during transfer and the difference between the two policies.

COSI’s [matched study design](../README.md#run-a-python-experiment) separates them with three conditions over identical scenarios:

1. **`stay`**: A keeps control throughout (baseline).
2. **`copy`**: A hands off to a new actor running the same policy (isolates transfer cost).
3. **`switch`**: A hands off to B running the candidate policy (measures total benefit against `stay` and policy gain against `copy`).

To study transport faults separately from policy changes, [Compare two handoffs](researcher.md) pairs a confirmed handoff against a lost confirmation while keeping both actors on the same policy.

## Where COSI earns its keep

| Setting | Question COSI helps answer |
| --- | --- |
| **Shared lab** | Did an earlier job keep moving the arm after the next session began? Generation fencing and rejected late commands make the boundary explicit. |
| **Robot software team** | Why did a previously working pick fail after a change? Offline replay checks old inputs against the new build without touching hardware. |
| **Evaluation lab** | Did the policy decline, did the supervisor withhold it, or did the robot try and miss? Each stage keeps its own record. |
| **Takeover studies** | When did control change hands? Timestamped revocations, retirements, and grants separate each ownership period cleanly. |

**What stays outside COSI:** Task definitions, benchmark grades, swarm planning, learned inference frameworks, and hard real-time physical safety stops—which must always remain independent of the supervisor and disk writes.

Next, read [Architecture](architecture.md), walk through [What to implement next](implementation-decision-tree.md), or consult the [Command lifecycle](reference/command-lifecycle.md) and [Streaming observations](reference/observation-streaming.md) references.
