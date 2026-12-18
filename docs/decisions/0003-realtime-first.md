# 0003. Evaluate in Realtime first

**Status** Realtime is the primary evaluation setting. It provides no hard timing guarantee.

## Decision

In Realtime, the world advances while the policy thinks and the supervisor waits. The Python and Rust mocks each read Linux monotonic time in their own scheduler thread.

A paused simulator could let request 42 arrive before its deadline simply because the clock stopped during a journal write. That would hide the [late dispatch case](0002-pure-decision-kernel.md#why-the-clock-is-an-input).

## Three timing obligation tiers

Separate obligations by what happens when a deadline is missed rather than treating all latency equally:

| Obligation | Behavior on a miss |
| --- | --- |
| Protective response with a hard deadline | Requires an independently validated response path outside Python and SQLite; low average latency cannot establish a hard bound. |
| Action with a freshness deadline | Suppress expired work at dispatch or receipt, record the refusal reason, and follow the device’s declared fallback. |
| Best-effort display and analytics | Reduce preview rate or defer export without blocking supervision; mark the trial incomplete if required evidence is lost. |

## Qualitative lessons from local timing trials

The local stress harnesses in [performance/](../../performance/cosi_perf/) reveal several structural trade-offs (treat exact timings as local measurements on the test host rather than portable guarantees):

- **Storage dominates durable approval latency.** Synchronous SQLite (`WAL` + `FULL`) waits on disk synchronization, and a competing writer on the same filesystem can consume the remaining execution window. Keep bulk telemetry off the approval path and keep stopping independent of disk writes.
- **Grouped evidence trades crash visibility for fewer commits.** Deferring up to two dispatch/receipt or suppression rows cuts transaction counts at high rates, at the cost of losing that recent un-flushed evidence if the supervisor crashes.
- **Hold bounds and reserves trade refusals for fewer overruns.** Tightening the hold cap, authorization horizon, and execution reserve prevents marginal late starts, though reserves cannot force an OS scheduler to wake on time.
- **Preemption depends on delivery latency.** Active preemption cuts old effects short only when revocation reaches the pack before the hold would naturally finish.
- **Independent timers and persistent/async IPC isolate stalls.** A separate Linux `timerfd` controller enforces hold expiry during an executor freeze, a persistent Unix socket removes per-exchange connection churn under load, and an asynchronous IPC worker keeps heartbeats and cancellations responsive while a controller reply is delayed.

## First integration check

Delay a queued command in the mock until its expiry. Stall the supervisor across that instant. Verify from the mock's own clock and event history that it advanced and refused the start. A silent mock could also produce zero starts.

The [integration tests](../../tests/realtime/test_mock.py) delay a command by 110 ms while the supervisor sleeps for 220 ms. An 80 ms window must yield an explicit expiry. A one-second window must produce a start and completion during the pause. Neither case establishes a physical response bound.

## Integrated supervisor timing

Run `pixi run --locked just durable --hz 100 --count 120 --repeats 2`. Repeat at 25, 50, 200 and 500 Hz. Each pass runs memory, strict SQLite and [grouped evidence](../reference/command-lifecycle.md#grouped-evidence) on Python and release Rust. The second pass reverses the order. Temporary databases live under `target/` on the repository filesystem.

The [driver](../../performance/cosi_perf/durable.py) submits a synthetic scalar observation with 8 ms from scheduled capture, a 1 ms hold and no inference delay. Both SQLite modes commit approval before release with WAL and full synchronization. Grouped mode sets the idle flush delay to one scheduling period. At low rates that choice can leave evidence in memory for longer. Each durable history must close cleanly and match offline replay.

Count on-time completions against **all scheduled attempts**, including skipped periods. Only the scorer inspects mock starts and completions. No privileged observation feeds back into supervisor decisions.

| Field | Interpretation |
| --- | --- |
| `commits`, `commits_per_attempt` | Successful transactions during the command loop, excluding session setup, retirement and close. Pending evidence can share the revocation transaction. A skipped period contributes no decision write. |
| `evidence_us`, `evidence_count` | Time from the dispatch check, including a suppression, to the commit containing that record. Includes time waiting for a receipt, the next decision and SQLite. |
| `peak_pending`, `replayed` | Largest number of buffered rows and number of events checked offline. |
| `submit_us`, `wake_us`, `age_us` | Proposal submission including persistence, scheduling lateness, and age at actual starts only. |
| `scheduled_to_install_us` | Scheduled revocation to the pack's first retirement response. `revoke_wait_us` covers delay before handling starts and `revoke_to_install_us` covers the remainder. |

These mock clocks establish no physical stopping bound. No performance threshold gates CI.

### Storage load

Run on Linux from the repository root. Start with a short smoke test, then repeat a condition long enough to see whether missed commands cluster. Each line of JSON describes a separate trial. The driver prints results after stopping the load and checking the history.

```sh
pixi run --locked just storage --count 100 --load competing-commit
pixi run --locked just storage --matrix --count 1000 --backend python --mode memory grouped --repeats 3
pixi run --locked just storage --matrix --load sequential-read competing-commit --intensity light moderate heavy --count 300
pixi run --locked just storage --load competing-commit --offset-us 0 5000 --count 300 --repeats 2 --samples
pixi run --locked just storage --load competing-commit --mode grouped --count 10000 --samples
```

[The runner](../../performance/cosi_perf/storage_stress.py) defaults to both executors, 100 Hz, 1,000 commands, grouped evidence and no competing I/O. `--matrix` includes all three journal modes and all six conditions. Explicit lists narrow those dimensions. Pass `--repeats 2` to repeat in reverse order. Each trial has its own temporary directory under `target/`. The worker and journal use separate files on that filesystem. This measures shared storage contention. Locking the supervisor database is a [different test](../../tests/contracts/test_journal.py).

| Load | Light | Moderate | Heavy | Method |
| --- | ---: | ---: | ---: | --- |
| `idle` | — | — | — | No extra worker. Other applications may still use the disk. |
| `sequential-write` | 10 MB/s | 100 MB/s | 300 MB/s | 1 MiB blocks in a 64 MiB ring, data sync every 16 writes. |
| `sequential-read` | 25 MB/s | 250 MB/s | 750 MB/s | Prewrite and sync 64 MiB. Request eviction of that file on each wrap. |
| `random-write` | 100 IOPS | 1,000 IOPS | 5,000 IOPS | Seeded 4 KiB writes within 64 MiB, data sync every 256 writes. |
| `competing-commit` | 10 Hz | 50 Hz | 100 Hz | Update one counter in a separate SQLite WAL database with full synchronization. |
| `burst` | 8 MiB | 64 MiB | 256 MiB | One write and data sync per second. Use several seconds of trial time. |

The [worker](../../performance/cosi_perf/storage_load.py) signals readiness after the first operation and remains active through retirement. The operation count includes that first operation. Worker throughput covers the worker's measured interval, which can be longer than the scheduled trial. Compare `load_metrics.ops_s` to `target_ops_s`. For MB/s divide `bytes` by elapsed seconds and one million. Linux process `read_bytes` and `write_bytes` can differ from requested bytes due to buffering. Device counters and system I/O pressure, when available, include unrelated activity. Neither proves why any single command stalled.

The CLI caps each trial at 100,000 commands and 30 scheduled minutes. The worker has a separate timeout and exits on pipe closure. Failure or timeout invalidates the trial. The worker reuses space, but total I/O grows with duration. Keep raw traces local.

#### Reading the measurements

The [timing probes](../../performance/cosi_perf/timing.py) run only in experiments. For approved durable proposals, `phases` reports elapsed and supervisor-thread CPU time in microseconds. The adjacent intervals add up per proposal. Percentiles from different intervals cannot be added.

1. Decision covers submission entry through the kernel result.
2. Encoding includes event construction, converting the input and serializing JSON.
3. Transaction covers opening SQLite's transaction and inserting rows up to the commit call.
4. Commit measures the call to SQLite including any waiting or checkpoint work.
5. Publication covers returning from the write and updating the live supervisor through the reply.

Submission covers all five. `submit_us` also counts refused requests. In-memory trials measure the whole submission and dispatch. Dispatch includes synchronous suppression writes when required. `remaining_budget_ns` in the per-command samples deducts the hold from the freshness window at submission return. A negative value means the hold no longer fits. Thread CPU time excludes waits. A long wall time alone cannot distinguish disk service from scheduling delays.

`--samples` includes one record per scheduled slot, in nanoseconds. Group percentiles from those records across trials. Count every non-completion toward `max_consecutive_misses`, including missed periods and unresolved commands. `max_start_gap_us` measures adjacent observed starts only and is null with fewer than two. It omits leading and trailing gaps. Scheduled revocation through installation includes time spent waiting for the session thread.

To test sensitivity to periodic interference, pass `--offset-us 0 5000`. This adds either zero or five milliseconds to the usual 5 ms wait after worker readiness. Both trials start their freshness clocks at their own scheduled observations. It does not synchronize the two processes. Compare even and odd slot indices when the competing writer runs at half the command rate.

Run `pixi run --locked just test tests/realtime/test_storage.py` for the [16 fixtures and offset regression](../../tests/realtime/test_storage.py). Timing thresholds stay outside CI.

## Run a load sweep

Run from the repository root. Each command compares the Python process with a release build of the Rust process. The [driver](../../performance/cosi_perf/stress.py) prints one JSON object per run. It alternates executor order and uses a fresh process for each run.

```sh
pixi run --locked just stress --rates 1000 5000 10000 15000 20000 --ms 600 --repeats 4
pixi run --locked just stress --rates 125 190 --hold-us 4000 --reserve-us 0 500 1000
pixi run --locked just stress --rates 1000 --hold-us 100 --reserve-us 0 100 250 1000
pixi run --locked just stress --rates 1000 --stall-ms 20
pixi run --locked just stress --rates 1000 --burst 8
pixi run --locked just stress --handoff --repeats 10
pixi run --locked just stress --handoff --max-hold-ms 20 --horizon-ms 1000 --repeats 10
pixi run --locked just stress --handoff --max-hold-ms 20 --horizon-ms 1000 --repeats 10 --preempt-us 1000
```

The stress profile defaults to a 5 ms hold cap and an 8 ms horizon. These are experiment inputs. Each scheduled target expires one period or one horizon after its planned arrival, whichever comes first. Unless overridden by `--hold-us`, its hold lasts a quarter period capped at 100 µs. Compare multiple `--reserve-us` values with the same requested hold. The driver reverses reserve and executor order on alternate repetitions. Count refusals as missed work even when they prevent overruns. The sender keeps a fixed schedule, including attempts missed while waiting for earlier receipts. It spins near release and can use an entire core. Bursts share one arrival and deadline. The one-slot queue can refuse work.

Count on-time completions as `(outcomes.completed - late_completions) / attempts`. The aggregate completed count includes late finishes for comparison with earlier runs. The driver checks every terminal event against the observed cutoff and records the excess in `overrun_us`. Count missing outcomes separately. Start age runs from planned arrival to the mock’s decision to start. Queue delay begins at receipt. Wake delay measures how late completion was observed relative to the nominal end. Successful start percentiles omit refusals.

Pass `--cpus S E` with two allowed CPU numbers for affinity. Compare defaults with `--tight-timers` to request 1 ns of Linux timer slack for the child. This temporarily changes the launcher’s slack during spawn and restores it immediately. No scheduling priority changes. Smaller slack can cost power and CPU time.

The handoff experiment measures revocation to invalidation and to the old hold’s observed completion. The driver compares immediate retirement with delays of 5 and 20 ms. Delayed cases release queued work 2 ms after receipt. A fourth case reserves 1 ms of hold headroom where possible. If the window cannot fit, count the refusal separately. The default lets running holds finish. A 20 ms hold can outlast a 10 ms response budget even with immediate invalidation.

Compare the last two runs to test [active preemption](../reference/command-lifecycle.md#active-preemption) with a simulated 1 ms stop delay. For started holds, `last_effect_us` measures revocation to the observed end. Subtract `invalidation_us` to isolate the interval after the pack received retirement. A late invalidation can consume the entire response budget before the stop begins. The driver waits before retrying retirement, so these times exclude confirmation and grant latency. Physical stopping behavior remains unmeasured.

## What to measure

- How old was the observation when the controller applied the first and last targets?
- How long after revocation did the last effect of the previous owner's work occur?
- Of all scheduled attempts, how many missed deadlines, were refused, or lacked execution evidence?

Schedule arrivals independently of completion. Compare timestamps only on a common clock or with a known error bound. The [handoff model](../../spec/Handoff.tla) checks event ordering and establishes no physical time bound.

## Test supervisor loss

The [watchdog driver](../../performance/cosi_perf/watchdog_stress.py) uses separate processes and a shared monotonic clock. The experiment defaults to a 6 ms watchdog, 2 ms healthy cadence and 1 ms simulated stop. Production settings remain open.

```sh
pixi run --locked just watchdog --mode healthy --timeout-ms 0
pixi run --locked just watchdog --mode healthy --timeout-ms 6 --interval-us 2000
pixi run --locked just watchdog --mode healthy --collect
pixi run --locked just watchdog --mode healthy --work-us 5000
pixi run --locked just watchdog --mode stall
pixi run --locked just watchdog --mode stall --preempt-us 0
pixi run --locked just watchdog --mode disconnect
```

- Healthy trials schedule 50 one-command cycles with a 100 µs hold. The same supervisor loop renews before each submission. Compare starts, heartbeats, failures, expiration and supervisor CPU time. The snapshot can precede the final start. Use `--collect` for garbage collection or `--work-us` for synthetic busy periods twice per run.
- Stall trials issue one heartbeat, submit 19 ms and 4 ms holds, then pause for 1–500 ms. The cap is 20 ms, horizon 100 ms and reserve 1 ms. `setup_us` includes both command exchanges. `pause_us` spans issuance to the renewal attempt. `renewal_us` includes its delivery. A successful renewal ends the trial. Otherwise check that no start crossed the deadline and measure detection lateness and the final observed end from heartbeat issuance.
- Disconnect trials close the input pipe after those two submissions. Check the recorded reason, discarded ID and terminal outcome. Closing input with a reader still attached exercises EOF handling. A full process crash can also lose the report.

Repeat with `--cpus SUPERVISOR EXECUTOR` and add competing work on each CPU separately. Count setup failures separately. These are workload observations on a shared host. No threshold gates CI.

## Freeze the executor

The [driver](../../performance/cosi_perf/controller_stress.py) pairs both executors with the same [independent Python controller](../reference/command-lifecycle.md#independent-controller). Each trial launches fresh processes. The launcher suspends only its own child and waits for suspension before timing the pause.

```sh
pixi run --locked just controller --mode freeze --repeats 5
pixi run --locked just controller --mode watchdog --repeats 5
pixi run --locked just controller --mode short --repeats 20
pixi run --locked just controller --mode load --repeats 4
```

- **Freeze** runs a 19 ms hold under a 20 ms cap, 100 ms authorization horizon and 1 ms reserve. Pauses range from 1 to 1,000 ms. Compare `hold_us` with `evidence_delay_us`. Only `ended_before_probe` confirms an end during suspension before the observer read the log.
- **Watchdog** adds one heartbeat, a 6 ms supervision window, 1 ms stop delay and queued 43. Require 43 to be discarded. The watchdog runs in the executor. If the executor sleeps through the hold, the controller can finish 42 before receiving any stop request.
- **Short** compares a 500 µs hold under a 1 ms cap with and without 10 ms suspension. Check `paused_before_due` and count missed setups separately. Polling can mask a slow autonomous timer.
- **Load** alternates inline and independent execution at 125–5,000 Hz with the same scheduled arrivals. Compare on-time completions per attempt, including refusals and overruns. Each period is the command window up to 8 ms. The extra process introduces encoding, socket and scheduling costs.

The controller uses Linux `timerfd` with an absolute monotonic deadline. Timer precision, scheduler latency and IPC overhead are separate measurements. These trials establish no hardware guarantees.

## Measure connection reuse

Run both executors against the same Python controller. Keep the exchange budget fixed while changing transports. Then change only the budget with a delayed report.

```sh
pixi run --locked just controller --mode load --transport both --metrics --rates 125 500 1000 2500 5000 7500 10000 15000 20000 --repeats 4
pixi run --locked just controller --mode soak --transport both --cycles 30000 --repeats 1
pixi run --locked just controller --mode delay --transport both --report-ms 20 --repeats 10
pixi run --locked just controller --mode delay --transport both --report-ms 20 --repeats 10 --exchange-us 2000
```

- **Load** reverses the engine and transport order on alternate runs. Compute `(outcomes.completed - late_completions) / attempts` across trials at each rate. Compare `queue_us` from receipt to start and `evidence_delay_us` from finish to observation. CPU times for external runs include final inspection. Child CPU times have clock-tick resolution.
- **Metrics** collect the first 16,384 successful exchanges per session. Check `sample_count` against `exchanges`. The round-trip percentiles exclude bind and include encoding, optional connection setup, scheduling, controller work and decoding. Sampling itself costs time.
- **Soak** repeats retirement with increasing generations after 1,000 warmups. Compare resident memory and descriptor counts in executor then controller order. This isolates connection churn from growth in command history.
- **Delay** holds for 1 ms and delays the poll response. Compare the independent result with the executor's decision and time since the actual end. A shorter budget can expose uncertainty sooner even when the command finishes on time. Treat any setup miss separately.

See the [session rules](../reference/command-lifecycle.md#controller-transport) before interpreting a timeout. These experiments make no hard scheduling guarantee.

## Test the IPC worker

The [driver](../../performance/cosi_perf/async_stress.py) runs Python and release Rust with synchronous IPC and the [optional worker](../reference/command-lifecycle.md#asynchronous-controller-worker). All four use a persistent stream and the same Python controller. The default four repeats rotate each configuration through every position per case. Each line is one JSON result.

```sh
pixi run --locked just async-ipc --mode heartbeat
pixi run --locked just async-ipc --mode cancel
pixi run --locked just async-ipc --mode freeze
pixi run --locked just async-ipc --mode load
```

- **Heartbeat** delays the completion report after a 5 ms hold. Compare an idle supervisor with one renewing at 10 ms. Check `heartbeat_event`, response time and `detection_late_us` against the effective 20 ms watchdog deadline. A missing detection after an uncertain exchange is recorded as null.
- **Cancel** delays the start acknowledgement and requests a stop at 3 ms during a 19 ms hold. Compare `cancel_response_us` at the supervisor, `cancel_arrival_us` at the controller and `hold_us`. A null arrival means the controller saw no stop.
- **Freeze** suspends the executor after start. Check `paused_before_due`, `ended_before_probe` and the delay until the executor observes the result.
- **Load** uses the same on-time fraction as the connection experiment. Compare this with CPU time and queue delays to measure the cost of another thread.

Select fault durations with `--delays 0 50 1000` or load cases with `--rates 1000 5000 --ms 300`. Count missed setups separately. At the one-second exchange budget, check for `controller_unknown` even when the controller recorded a completion.

## Trade-off

Timing variation makes failures harder to explain. Use [Standard and Privileged](../concepts.md#three-evaluation-settings) simulation settings alongside Realtime to investigate them. **Standard** pauses between calls while preserving observation limits. **Privileged** allows inspection of simulator state and exploratory resets. Report these results separately from Realtime trials.
