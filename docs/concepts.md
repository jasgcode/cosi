# How handoffs work

A submits command 42. Before it reaches the arm, B asks to take over. Can command 42 still start?

**Yes, until the pack learns that A lost control.** Once the supervisor processes the revocation, it stops approving A’s work. It cannot recall a message already in transit. The pack is the adapter at the point of execution, so it gets the last chance to reject the command.

## Follow one command through the system

Think of the arm as one **resource**. A **generation** is a number that identifies one period of control over that resource. A’s command carries generation 7. The supervisor expects the pack to install generation 8 before B can take over.

```mermaid
flowchart TD
    A["A sends command 42 under generation 7"] --> R["Supervisor revokes A. B waits."]
    R --> P["Pack installs generation 8"]
    P --> D["Pack rejects late commands from A and finishes or interrupts active work"]
    D --> C{"Did the supervisor receive the matching confirmation?"}
    C -->|Yes| G["B can make a fresh request for control"]
    C -->|No| W["B stays blocked"]
```

If 42 arrives between revocation and installation of generation 8, it can still start. If it arrives after installation, the pack rejects it. The pack **retires** A’s work once it has ruled out late starts and ended any active command from A.

The supervisor checks the session, resource and generation on the confirmation. A message about a gripper, a previous session or generation 7 cannot release the arm to B. If B already received a refusal, B needs a new request ID. Reusing the old ID returns the original answer.

The pack confirms each retirement once. If that message is lost, asking again returns `wrong_generation`, and B stays blocked for the rest of the session. COSI has no recovery step for this yet.

[Run the lost-confirmation example](researcher.md) to see why a record of retirement in an observer’s log cannot grant B control.

## What did the experiment prove?

A policy asks for a 20 ms hold at a target angle. Several questions sound similar but require different evidence.

| Question | Where to look |
| --- | --- |
| What angle did the policy request? | The submitted joint target, its units and joint order |
| Did the supervisor allow it? | The approval or refusal in the decision history |
| Did the command leave the supervisor? | The dispatch result after COSI checked ownership and time again |
| Did the pack apply the input? | A start report and an execution outcome |
| Did the arm reach the target? | Measured joint positions and velocities |
| Did the task succeed? | The study’s scoring rule and observations |

In the [MuJoCo pack](../packs/sim/README.md#lockstep-execution-in-mujoco), `completed` means the input was applied for its allotted time. The arm may still be moving. In the [scripted task](researcher.md), the score uses the last angle from a command that started. It has no measurement of motion.

If a report goes missing, keep the outcome `unknown` until there is evidence for it. [Offline replay](reference/command-lifecycle.md#offline-decision-replay) checks how COSI decided. It cannot reconstruct missing joint motion.

## Three time scales and four timeouts

The policy takes time to think. The supervisor takes time to check and record the request. The controller applies the input over a third interval. Which clock advances during each delay depends on the experiment.

| Check | Question |
| --- | --- |
| [Observation freshness](reference/observation-streaming.md#follow-a-frame) | Are the inputs recent enough and close enough in time to use together? |
| [Command expiry](reference/command-lifecycle.md#bounded-execution) | Can the hold still finish within the authorized window? |
| [Execution reserve](reference/command-lifecycle.md#execution-time-reserve) | After accounting for the requested hold, is enough spare time left to start? |
| [Watchdog](reference/command-lifecycle.md#local-watchdog) | Has supervision stopped making progress? |

For example, a 20 ms hold cannot start with 19 ms left. With 20 ms left it fits exactly if the required reserve is zero. A fresh heartbeat cannot extend the command’s deadline.

## Three evaluation settings

These describe how you run a study. The built-in `Experiment` accepts only the Python and Rust mocks, both with scripted time.

| Setting | What happens while the policy thinks? | Example |
| --- | --- | --- |
| Standard | The world waits. The study controls when time advances. | The scripted experiment and [lockstep MuJoCo](../packs/sim/README.md#lockstep-execution-in-mujoco) |
| Realtime | The clock keeps advancing. Inference and storage delays can cost a command its chance to start. | [Live executor trials](decisions/0003-realtime-first.md) |
| Privileged | The researcher can inspect hidden state or control resets for diagnosis. | Debugging a simulator outside the scored trial |

Use Realtime trials to investigate delays. They provide no guarantee that deadlines will be met. Keep privileged diagnostics separate from results obtained with the observations available to the policy.

## Separating handoff cost from policy quality

If B improves tracking after taking over, was the improvement worth the wait? Compare three conditions on the same target motion. Keep A throughout (`stay`), transfer to a copy of A’s policy (`copy`), then transfer to the candidate policy (`switch`).

The difference between `copy` and `stay` isolates the handoff. Comparing `switch` with `copy` isolates the policy change. [Run the three conditions](python.md) or see [which component owns each decision](architecture.md).
