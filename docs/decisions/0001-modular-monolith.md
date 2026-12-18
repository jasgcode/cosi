# 0001. Keep one supervisor per cell

**Status** Implemented for [one in-memory session](../reference/command-lifecycle.md#in-memory-supervisor) with a single controlled subsystem. [Durable recording](../reference/command-lifecycle.md#durable-decision-journal) is optional.

## Decision

Keep ownership, validation, and the decision journal under one supervisor per [cell](../architecture.md). These modules run in one process and ship together as a modular monolith. Run agents and robot packs in separate processes.

Separate three boundaries cleanly: **repository** (one checkout so protocol, kernel, and pack changes stay reviewed together), **module** ([Tach](../../tach.toml) keeps `cosi.kernel` pure and independent of execution, supervisor, and optional packs), and **process** (executors, controllers, and simulator plants run in isolated child processes so a blocked driver cannot freeze supervision).

## Why one order matters

Suppose A submits request 42 while an operator revokes A. The supervisor must decide which event came first. If revocation wins, the supervisor refuses the request. If approval wins, the supervisor still has to account for any work it already sent.

Separate services for ownership and validation would need a protocol to agree on that order during failures. Keeping drivers inside the supervisor would let a blocked driver stall every decision in the cell.

## Why several swarms can share one executor

A swarm chooses what to propose. One supervisor resolves conflicts over the same resources, even when the proposals come from different swarms. Separate supervisors for the same arm would force the executor to arbitrate competing grants.

The first mock pack runs independently of the supervisor. Its executor can reject stale work and report retirement. It cannot grant ownership. A separate executor service and cross-cell delegation can wait until a trial needs them.

## Where a research framework fits

Keep the research loop outside the supervisor. A framework can replace a policy, schedule an ablation or rescore a recording without changing who can act. Keep simulator SDKs and native control mappings in optional packs. Share the execution rules across backends. A new backend must reject commands it cannot represent, even if another pack accepts them.

## Cost and reason to revisit

A slow journal write can delay unrelated requests. A separate pack also adds communication delay and can lose a [retirement report](../reference/command-lifecycle.md#ownership-transfer).

Measure queue delay under load. Move expensive planning and image processing outside the supervisor first. Consider splitting the supervisor only if contention still causes missed deadlines and the replacement preserves handoff and recovery behavior.
