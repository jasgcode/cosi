# 0001. Keep one supervisor per cell

**Status** Proposed for the first runtime.

## Decision

Keep ownership, validation, and the decision journal under one supervisor per [cell](../architecture.md). These modules run in one process and ship together as a modular monolith. Run agents and robot packs in separate processes.

## Why one order matters

Suppose A submits request 42 while an operator revokes A. The supervisor must decide which event came first. If revocation wins, the supervisor refuses the request. If approval wins, the supervisor still has to account for any work it already sent.

Separate services for ownership and validation would need a protocol to agree on that order during failures. Keeping drivers inside the supervisor would let a blocked driver stall every decision in the cell.

## Cost and reason to revisit

A slow journal write can delay unrelated requests. A separate pack also adds communication delay and can lose a [retirement report](../reference/command-lifecycle.md#ownership-transfer).

Measure queue delay under load. Move expensive planning and image processing outside the supervisor first. Consider splitting the supervisor only if contention still causes missed deadlines and the replacement preserves handoff and recovery behavior.
