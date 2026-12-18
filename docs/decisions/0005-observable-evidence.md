# 0005. Separate decisions, execution and scores

**Status** Implemented across [session.py](../../src/cosi/supervisor/session.py), [journal.py](../../src/cosi/supervisor/journal.py), [identity.py](../../src/cosi/experiments/identity.py), and [episode.py](../../src/cosi/experiments/episode.py). Verified by [test_integrity.py](../../tests/contracts/test_integrity.py).

## Decision

Four facts can all be true for the same request: COSI approved it, its deadline passed before dispatch, the pack never received it, and a later move still succeeded at the task. A single pass/fail flag loses that story. Keep **decision**, **dispatch**, **execution evidence**, and **task outcome** distinct across every recorded trial, and fail closed whenever durability or evidence integrity is uncertain.

1. **Commit before transport release.** When durable journaling is enabled, the supervisor commits the request, decision, retry identity, and authorized command before dispatch can release the message, then rechecks ownership, generation, and remaining time after the write completes ([command lifecycle](../reference/command-lifecycle.md#durable-decision-journal)).
2. **Fail closed on uncertain writes or lost reports.** A failed or uncertain commit disables further grants and releases in that session (`JournalError`) while still allowing local authority withdrawal. A missing retirement report keeps the successor blocked even if an independent observer sees the pack is idle.
3. **Preserve `unknown` explicitly.** Interrupted journals leave execution `unknown`; missing start reports or cut-off final readings leave tracking error or task outcome as `unknown` rather than zero or implicit failure. Never infer execution from absence or feed observer-only history into supervisor decisions.
4. **Freshness and bounded response are part of correctness.** A faster path that acts on stale observations and a slower path that rejects them run different experiments. Exclusive expiry checks and observation age bounds are enforced at admission, dispatch, and execution ([concepts](../concepts.md#three-time-scales-and-four-timeouts)).
5. **Bind evidence to run identity.** Every planned study freezes `manifest.json` and `assignments.jsonl` before execution, binds each run to `run.json`, and derives each episode’s session ID with SHA-256 over the run identity and assignment. Rescoring rejects mixed sessions, swapped files, malformed readings, and impossible timings.
6. **Keep task scoring in the harness.** COSI records authority and execution evidence; the experiment harness defines the task, interventions, and grading rule.

## Cost and reason to revisit

- Synchronous `WAL` + `FULL` commits consume milliseconds of the execution window and contend with competing storage writers on the same filesystem. Opt-in [Grouped evidence](../reference/command-lifecycle.md#grouped-evidence) batches dispatch/receipt or suppression rows at the cost of losing up to two un-flushed evidence rows on a crash.
- Strict run-identity verification rejects legacy unbound recordings, which must stay preserved with their original revision.
- Revisit these boundaries only if a deployment requires authenticated non-local transport, cross-crash restart reconciliation, or shared multi-cell delegation while preserving the same auditability guarantees.
