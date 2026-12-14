# COSI architecture

Agent A submits request 42 while it controls an arm. The supervisor approves the request, but the message arrives after B takes control. Who can still prevent 42 from starting?

The supervisor can stop sending new work. The robot adapter, called the **pack**, can reject work already in transit. The [handoff model](../spec/Handoff.tla) explores what happens between revocation at the supervisor and invalidation at the pack. The [Python kernel](../src/cosi/kernel/step.py) implements the supervisor’s handoff decisions. The shell, journal, pack and controller below are proposed.

## One cell can serve several swarms

A **cell** groups resources that need a common order for competing requests. A commands an arm by joint angles. B requests control through a Cartesian interface. Both target the same arm, so one supervisor orders their claims. C can keep reading the camera under separate permission.

Each swarm can plan independently. The harness runs and scores the trial. Swarm membership alone grants no control over the robot.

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
- The executor can refuse previously approved work. Only the supervisor can grant control. The first [Realtime](decisions/0003-realtime-first.md) mock pack will perform the execution checks in a separate process.
- The controller tracks targets. If it queues work internally, the pack needs a way to enforce the [start checks](reference/command-lifecycle.md#proposed-runtime-rules) there.

## What stays open

The proposed command intermediate representation (IR) records what an action means, including resources, units and timing. Keep the original tensor or native request. Reject a conversion that loses required behavior. The encoding and journal storage engine remain open.

Reuse backend execution where it meets the contract. Rust is the preferred candidate if COSI needs its own native executor. Use the [integration tree](implementation-decision-tree.md#choose-an-integration) to decide. Neither the model nor the Python mock requires a Rust toolchain.
