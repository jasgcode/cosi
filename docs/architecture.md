# COSI architecture

Agent A submits request 42 while it controls an arm. The supervisor approves the request, but the message arrives after B takes control. Who can still prevent 42 from starting?

The supervisor can stop sending new work. The robot adapter, called the **pack**, can reject work already in transit. The [handoff model](../spec/Handoff.tla) explores what happens between revocation at the supervisor and invalidation at the pack. The runtime below is a proposal.

## How a command reaches the arm

```mermaid
flowchart TD
    Agent[Agent] -->|Request| Shell
    subgraph Supervisor[One supervisor per cell]
        Shell[Shell] -->|State, time, event| Kernel[Decision kernel]
        Kernel -->|Decision and next state| Shell
        Shell -->|Record decision| Journal[(Journal)]
    end
    Shell -->|Dispatch after recheck| Pack[Robot pack]
    Pack -->|Execution reports| Shell
    Pack -->|Validated targets| Controller[Controller]
    Journal -->|Recorded inputs| Replay[Offline replay]
```

A **cell** groups resources that need a common order for competing requests. Two clients using different interfaces to move the same arm belong to the same cell.

- The [supervisor](decisions/0001-modular-monolith.md) orders requests and ownership changes. Its shell reads clocks, records decisions, and communicates with the pack.
- The [kernel](decisions/0002-pure-decision-kernel.md) decides what the current owner may do. Offline replay runs the same decision logic without contacting a device.
- The pack checks whether work may still start. The controller tracks targets while the policy computes its next request.

In [Realtime](decisions/0003-realtime-first.md), the world keeps moving throughout this exchange. The [command lifecycle](reference/command-lifecycle.md) explains how request 42 can have both a valid approval and a later rejection.

The proposed runtime preserves the original policy tensor or native request. The shared command format and storage engine remain open choices.
