# Command lifecycle

An approval records permission at a point in time. A start requires separate evidence from the pack. The evaluation harness scores the task independently of both. See [0005. Separate decisions, execution and scores](../decisions/0005-observable-evidence.md).

| Question | Section |
| --- | --- |
| Who can submit a command? | [Supervisor](#in-memory-supervisor) and [ownership transfer](#ownership-transfer) |
| Which decisions survive a crash? | [Journal options](#choosing-a-journal-writer) and [replay](#offline-decision-replay) |
| How do I resume or score a study? | [Experiment manifests](#experiment-manifests) and [episodes](#scientific-episodes) |
| How long can a target run? | [Execution bounds](#bounded-execution), [cancellation](#individual-cancellation) and [preemption](#active-preemption) |
| What happens if a process freezes? | [Watchdog](#local-watchdog) and [independent controller](#independent-controller) |

## What the kernel checks today

The [action tests](../../tests/kernel/test_actions.py) cover conversion and current access. A positive integer `hold_ns` describes one requested hold interval. The space sets its maximum. The mock fixture uses 20 ms. At the end of a hold, behavior depends on the backend. The scripted scorer retains the last started target. The [MuJoCo pack](../../packs/sim/README.md#lockstep-execution-in-mujoco) replaces it with the measured pose. Neither outcome proves the joint has settled.

[Authorization](../../src/cosi/kernel/authorization.py) binds the immutable target to the current owner, generation, session, command ID and time window. The Python supervisor checks authority and remaining time again at dispatch. The harness can delay delivery after that check.

## In-memory supervisor

The [supervisor](../../src/cosi/supervisor/session.py) handles one controlled subsystem in a short, trusted session. Create it on the thread that processes events. Route concurrent producers through that thread. It owns decision order and reads a monotonic clock. A scripted trial can supply a clock instead. Only the trusted driver calls `revoke`, `dispatch` and `observe`. Give policies their own actor-bound clients. This Python interface assumes trusted callers.

In a Pixi Python session, hold back A's command until after B takes control. Also delay the retirement reply so B asks twice with the same request ID.

```python
from time import monotonic_ns

from cosi.execution.client import executor
from cosi.execution.protocol import open_session
from cosi.kernel.actions import JointSpace, JointTarget
from cosi.kernel.authorization import ExecutionLimits
from cosi.kernel.resources import Cell, Interface, ResourceMap
from cosi.kernel.step import Owned
from cosi.supervisor import Supervisor

ms = 1_000_000
space = JointSpace("v1", "joint", "arm", ("elbow",), ((-1, 1),), 20 * ms)
limits = ExecutionLimits(space.max_hold_ns, 1000 * ms)
resources = ResourceMap("trial", (Interface("joint", "arm", "control"),), {})
cell = Cell(resources, {"arm": Owned("A", 7)})
supervisor = Supervisor(cell, space, limits)
a, b = supervisor.client("A"), supervisor.client("B")

with executor(realtime=True) as send:
    assert send(open_session("trial", 7, space, limits))["event"] == "opened"
    target = JointTarget(space, (0.25,), 5 * ms)
    reply = a.submit("move", target, expires_ns=monotonic_ns() + 900 * ms)
    assert reply.command_id is not None
    delayed = supervisor.dispatch(reply.command_id).message
    assert delayed is not None
    assert supervisor.revoke("A", successor="B") == "revoked"
    report = send(supervisor.retirement_request())
    assert b.request_control("g1").outcome == "refused"
    assert supervisor.observe(report) == "confirmed"
    assert b.request_control("g1").outcome == "refused"
    assert b.request_control("g2").outcome == "granted"
    assert supervisor.observe(send(delayed)) == "stale_generation"
```

- **Identity.** Each actor has a request namespace per session. Same ID and content returns the original decision with current dispatch and execution evidence. Different content conflicts. Use `a.status("move")` to query without retrying. Command numbers increase across owners.
- **Release.** `dispatch` checks the current owner, generation and remaining time. It releases a message to the driver at most once. Releasing a higher ID first suppresses older pending IDs. A release records no proof of receipt. The driver controls transport and passes back only delivered replies.
- **Evidence.** `supervisor.events` orders decisions and delivered reports, even at equal clock readings. A report can carry an earlier pack timestamp. Never feed the independent observer's `inspect` history into the supervisor. A live start may remain unknown to the caller.
- **Transfer.** A dropped retirement reply leaves the transfer pending. Retry while the pack reports `draining` or `retiring`. A retry after a lost final reply can return `wrong_generation`, which cannot grant B control.

Run the [16 scripted cases](../../tests/fixtures/supervisor.json) and live transfer checks with `pixi run --locked just test tests/contracts/test_execution.py tests/realtime/test_mock.py -k supervisor`. Use `just full-matrix` instead of `just test` to repeat idle cases on both executors. By default, session records disappear on exit. Opt into the journal below for recovery.

### Policy results and ownership periods

Call `client.submit_proposal(request_id, proposal)` with the whole inference result. The supervisor checks the original actor, session, registered space, generation, input freshness and inference timing. It assigns its own command ID. Set the cell’s [observation requirements](observation-streaming.md#follow-a-frame) to enforce the experiment’s input age and source limits. The journal retains these requirements, the snapshot, job and bounded target. Rejected nonfinite readings use an explicit JSON tag so replay can reproduce the refusal. If A hands off to B and later regains control, a result from A's earlier turn is stale. Reserve `client.submit` for fresh direct targets.

At the last unsigned 64-bit generation, revoking the owner returns `generation_exhausted`. The resource stays blocked. No successor or retirement request can reuse that generation. End the trial and reconcile the backend before starting another session. Independent execution limits still govern work in flight.

## Choosing a journal writer

Omit `journal` for an in-memory session. Pass an open `Journal` for SQLite recording. Its default policy persists receipts and suppressions synchronously. [Grouped evidence](#grouped-evidence) can reduce writes at the cost of losing recent evidence after a crash. Both modes wait for durable approval. Storage contention can delay dispatch and revocation even when agents respond immediately.

For another storage format or write strategy, pass an object matching [`JournalWriter`](../../src/cosi/supervisor/session.py) to `Supervisor(..., journal=writer)`. No registration or subclassing is required. The caller owns opening, idle work and closing the writer.

| Member | Responsibility |
| --- | --- |
| `start(cell, space, limits, first_command_id)` | Bind one session and preserve the starting configuration. |
| `append(event, payload)` | Preserve sequence, timestamps and inputs. Commit authorization and ownership decisions before returning. Snapshot any deferred evidence and document when it can be lost. |
| `flush()` | Persist pending rows or raise before the supervisor reads the clock for dispatch. |
| `failed` | Stay true after a failed or uncertain write. The supervisor can still withdraw authority locally. |

The writer must raise on failed or uncertain writes and reject subsequent appends and flushes. The protocol checks method signatures only. Test failure handling and recovery before relying on a custom writer. The bundled reader and replay CLI expect SQLite. For another format, supply a reader that builds a compatible `History` for [offline replay](#offline-decision-replay).

## Durable decision journal

Pass a [Journal](../../src/cosi/supervisor/journal.py) to opt into one local SQLite file per session. Start with a new path, a unique session ID and a build identifier. This example uses the imports, space, limits and target above.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from cosi.supervisor import Journal, read_journal

resources = ResourceMap("recorded", (Interface("joint", "arm", "control"),), {})
trial = Cell(resources, {"arm": Owned("A", 7)})
with TemporaryDirectory() as directory:
    path = Path(directory) / "trial.sqlite"
    with Journal(path, build="example", clock_domain="scripted") as journal:
        now = 10 * ms
        driver = Supervisor(trial, space, limits, journal=journal, clock=lambda: now)
        decision = driver.client("A").submit("move", target, expires_ns=50 * ms)
        assert decision.command_id == 1
        now = 50 * ms
        assert driver.dispatch(1).message is None
    history = read_journal(path)
    assert history.closed
    assert history.status("A", "move").dispatch == "expired"
```

Use a persistent path outside the checkout for a real study. The synchronous writer uses WAL and full synchronization. Versioned JSON inside SQLite preserves Python integer IDs and timestamps across the full unsigned protocol range. Keep SQLite sidecar files with an interrupted database.

- **Approval.** One transaction saves the original request, result, retry identity and any authorized command. A separate session record holds the initial cell and configuration. Refusals, grant requests, retries, conflicts and delivered reports also have ordered records.
- **Release.** Recheck time and authority after approval commits. Return a valid message without another disk wait. The release record waits for the next transaction, explicit `journal.flush()`, next dispatch check or clean close. By default, suppressions and receipts commit immediately. Driver release, receipt and execution are distinct.
- **Failure.** A failed or uncertain write raises `JournalError` and disables new grants and releases for that session. Revocation withdraws authority locally even if its write fails. The driver can still request retirement. A synchronous commit can delay handling incoming revocations. Keep independent expiry and stopping in the executor.
- **Inspection.** `read_journal` opens a read-only snapshot. An open or interrupted writer has no clean close marker. An approval alone leaves dispatch and execution unknown. Reading never resumes a session or resends commands. Kernel replay remains separate.

Run `pixi run --locked just full-matrix tests/contracts/test_journal.py` for the [20 cases](../../tests/fixtures/journal.json) on both mocks, live handoffs and storage checks. Killing the writer tests process failure. It establishes no power-loss or hardware timing guarantee.

### Grouped evidence

The default journal commits each receipt and suppression before returning. Opt in to group evidence when the next request may arrive soon.

```python
from cosi.supervisor import GroupedEvidence, Journal

policy = GroupedEvidence(max_delay_ns=10 * ms)
with TemporaryDirectory() as directory:
    path = Path(directory) / "grouped.sqlite"
    with Journal(path, build="trial", clock_domain="scripted", policy=policy) as journal:
        now = 10 * ms
        driver = Supervisor(trial, space, limits, journal=journal, clock=lambda: now)
        driver.client("A").submit("move", target, expires_ns=50 * ms)
        now = 50 * ms
        assert driver.dispatch(1).outcome == "expired"
        assert read_journal(path).status("A", "move").dispatch == "unknown"
        assert journal.flush_deadline_ns == 60 * ms
        now = 60 * ms
        journal.flush_if_due(now)
        assert read_journal(path).status("A", "move").dispatch == "expired"
```

This uses the same setup as the example above. See [the live comparison](../../performance/cosi_perf/durable.py) for the single-writer loop.

- **What can wait?** One dispatch and its matching `received` report, or one `expired` or `insufficient_time` suppression. At most two serialized rows for one command wait in memory. Later evidence never extends the first row's deadline.
- **What commits?** The next synchronous event writes pending rows first in the same transaction. Approvals, grants, revocations, retirement, faults and terminal reports remain synchronous. Explicit flush, another dispatch check and clean close also drain pending evidence. The supervisor still rechecks time and authority after approval commits.
- **Who wakes the writer?** Use `journal.flush_deadline_ns` in the wait for input, in the same clock domain as the supervisor. When idle, call `journal.flush_if_due(now_ns)` on the session thread. If revocation is already due, process it first. Its write includes pending rows. No background thread services the deadline. Scheduling, blocked I/O and commit latency can extend the time to persistence.
- **What survives?** A live caller can see a receipt or suppression that is absent after a crash. If only approval survived, dispatch and execution are unknown. Never resend based on missing evidence. An uncertain commit blocks new grants and releases. Replay checks the committed prefix in original order.

Run `pixi run --locked just test tests/contracts/test_grouped_journal.py` for the [grouped journal checks](../../tests/contracts/test_grouped_journal.py). The interruption test exits after SQLite inserts and before commit. A separate test loses the acknowledgment after a successful commit.

### Offline decision replay

Run `pixi run --locked just replay path/to/trial.sqlite` from the repository root. In Python, use `from cosi.supervisor.replay import replay` and `result = replay(history)` on a snapshot returned by `read_journal`.

[Replay](../../src/cosi/supervisor/replay.py) rebuilds the starting cell, limits and action space. It gives the current supervisor each recorded input at its original observation time and compares the resulting event fields and encoded approvals. It discards dispatch messages locally. No executor, live clock or model inference participates.

An interrupted session can match through the last committed event. A match leaves missing execution evidence unknown. A structural error raises `JournalError`. A decision mismatch raises `Divergence` with the first affected event and field. The CLI returns a nonzero exit code for either failure. The build identifier describes the recording. Replay uses the installed code, so compare the same build for reproduction or another build to investigate a rule change.

## Experiment manifests

Use the [Python example](../python.md) first. The installed `cosi.experiments` package accepts an `Experiment` or builds one with `Experiment.from_dict(settings)`. Pass ordinary Python values from your own configuration system. The shipped experiment supports one scripted reversal, one joint and at most one handoff.

- **Plan.** `plan(directory, study)` freezes a versioned `manifest.json` and ordered `assignments.jsonl` before launching anything. The plan ID covers the resolved settings and assignment digest. `load_plan(directory)` checks both. Each scenario and repetition gets all conditions in a shared group. The seed rotates order. It does not randomize the task or make repeats independent.
- **Run.** `run(study, output=directory, policies=bindings)` plans and executes. Omit `output` for a new run on each iteration. `run(directory, policies=bindings)` continues only unstarted assignments. Use one writer per directory. Existing attempts, including failures and uncertain work, remain intact. Use `retry(directory, episode_id, policies=bindings)` for a separate attempt under `retries/`. Retries stay outside the original comparison.
- **Score.** `summarize(directory)` recomputes the report from saved evidence without invoking policies or executors. Each difference is the later condition minus the earlier one, averaged over their complete matched pairs. Lower error is better. Check pair counts against planned groups. Missing evidence can bias comparisons. The run also exports one row per original assignment in `results.jsonl`.

Built-in policies are `half` and `follow`. Custom functions take one scalar `Frame` and return a joint target in radians within [−1, 1]. Use stateless functions and versioned names. A manifest stores names, not executable code or model weights. Change the name and use a fresh directory when a policy changes. Rebind custom functions only to run new work. The task samples at 0 and at the reversal or delayed takeover, waits one scripted millisecond per prediction and requests a 1 ms hold. Declare any differences in `successor`, `delay_ms`, `drop_confirmation` or `freshness_ms` in `vary`.

To use Rust, build `cargo build --locked -p cosi-executor` in the checkout. Set `backend="rust"` on the experiment and pass `binary=Path("target/debug/cosi-executor")` to `run`. The wheel includes the Python mock. Rust still uses the same Python experiment runner.

### Optional shell interface

Use `cosi run` for a quick Python mock or supply a JSON definition, a YAML file with the optional `yaml` extra, or a saved directory. Prefix a command with `cosi agent` for JSON output. The CLI runs built-in policies. Use Python to supply callbacks.

```sh
echo '{"name":"demo","repetitions":2}' | cosi agent plan - --out cosi-runs/demo
cosi run cosi-runs/demo
cosi agent summarize cosi-runs/demo
```

Run `pixi run --locked just test tests/contracts/test_experiment.py` to check the [20 fixture behaviors](../../tests/fixtures/experiments.json), both executors, custom functions and the CLI.

## Scientific episodes

An episode covers one assigned attempt, including changes of control. The first [scorer](../../src/cosi/experiments/episode.py) uses a scripted clock starting at zero, a single mock joint and at most one transfer. Run `pixi run --locked just test tests/contracts/test_episode.py -v` for [16 cases](../../tests/fixtures/episodes.json) per executor.

The first execution creates `run.json` alongside the frozen manifest. Repeating the plan in a fresh directory generates a new run ID. Resuming keeps the original ID. Each attempt has a session ID computed with SHA-256 over the run ID, plan ID and complete assignment. A retry has its own assignment and session. This catches accidental file swaps. It cannot authenticate a writer who can replace all the files.

The [trial driver](../../tests/contracts/test_episode.py) writes a fresh directory for each attempt. A custom recorder must use `recorder.session` for the executor, resource map and snapshots.

| File | What it tells you |
| --- | --- |
| `assignment.json` | Before setup, record the run and plan IDs, episode and pair IDs, policies, condition, backend, target every millisecond, starting setpoint, tolerance, evidence cutoff and scorer version. |
| `decisions.sqlite` | One session bound to the run and assignment. The ordinary supervisor journal holds submitted proposals, their input frames, decisions and delivered reports. An unsuccessful setup has no journal. |
| `evidence.json` | The harness records the session ID, elapsed wall time, end time, reason, independent reports and their receipt times, inspected starts and the final mock observation before reset. |

Use `pixi run --locked just rescore path/to/episode` after the executor exits. In Python, use `score(read_episode(directory))` from `cosi.experiments.episode`. Decision replay separately checks the SQLite file. Observer reports never authorize a handoff.

For each millisecond before the horizon, compare the reference to the last started first-joint setpoint, beginning with the initial value. Average the absolute differences over the entire window. This is a mock tracking proxy. The final task check uses a separate sample at the horizon and the declared tolerance. In the fixture the harness derives this sample from the mock setpoint. There is no physical sensor.

A verified empty start list scores the initial value throughout. Missing start times, missing history or a short run leave full-window error unknown. Missing final evidence leaves the task outcome unknown. Count all assigned attempts, including setup failures. Only use evidence received by the cutoff. The first handoff delay runs from supervisor revocation to the successor’s first observed start. Input ages use the newest frame of each observed proposal start. Deadline misses count distinct requests or commands with a timing refusal or overrun visible to the supervisor.

Scoring rejects mixed sessions, invalid joint readings and impossible timing. Input must arrive before or at selection. A start must follow approval and dispatch, respect the earliest start time and leave enough time for the hold. A missing or late final reading still leaves the task outcome unknown.

Older recordings without a run identity cannot pass these checks. Preserve them with their original COSI revision. Run a fresh study to collect bound evidence. Avoid inventing IDs for old results.

The harness writes observer evidence at close. If it crashes first, retain the assignment as an incomplete attempt. The SQLite journal alone cannot supply a full episode score.

## Bounded execution

Pass the same trusted [execution limits](../../src/cosi/kernel/authorization.py) to authorization, dispatch and session setup. The hold cap must be positive, at most the action space maximum and no longer than the authorization horizon. The kernel refuses oversized requests. It never truncates them. Each pack permits one running hold and one pending target.

| Limit | What it controls |
| --- | --- |
| `max_hold_ns` | Maximum requested duration of one hold. Check observed completion against the same cap from the actual start. |
| `max_authorization_horizon_ns` | Maximum time from issuance to expiry, including travel and queueing. |
| `expires_ns` | Absolute end of this command’s authority. The entire nominal hold must fit. |

The supervisor stamps `issued_ns` at approval. Both executors check that it precedes or equals receipt and `not_before_ns`. Delaying a release, retrying delivery or waiting in the queue cannot move the deadline. There is no implicit renewal. Messages use one clock domain and trusted local pipes.

In the [bounds fixtures](../../tests/fixtures/bounds.json), issuance at 0 with a 5 ms cap and an 8 ms horizon allows a 5 ms hold to start at 3 ms. One nanosecond later it no longer fits. A 4 ms hold starting at 2 ms should end at 6 ms. Its observed cutoff is 7 ms, the earlier of expiry and start plus the cap. Finishing exactly at the cutoff succeeds. A later wake produces a terminal `overrun` with the observed `at_ns` and excess `overrun_ns`. The mock clears the running command at observation. A delayed wake can exceed either bound.

Inspection reports `outstanding_ns`, the time remaining until the latest expiry among pending and running work, floored at zero. Scripted inspection uses the last supplied clock reading. Realtime inspection samples the local clock. `peak_outstanding_ns` records the largest such interval at admission. These measure authorization held by the pack. They exclude messages in transit. Zero outstanding time never substitutes for a retirement confirmation.

### Execution time reserve

Set `execution_reserve_ns` when opening a trusted session. It defaults to zero and must be smaller than the hold cap. Authorization, dispatch, receipt and start require the hold plus the reserve to fit both the cap and remaining time. If the hold alone fits, a failed margin check returns `insufficient_reserve`. An ordinary timing failure keeps its original reason.

With a 5 ms cap, an 8 ms window and a 1 ms reserve, a 4 ms hold can start up to 3 ms after issuance. A 5 ms hold is refused. The executor preserves the original duration, expiry and overrun cutoff. The reserve leaves time for a late wake. It does not change scheduler latency.

## Scripted execution protocol

Use `pixi run --locked python -m cosi.execution` or `cargo run --locked --quiet -p cosi-executor`. Both read one JSON object per line and return one reply per line. A live watchdog session also emits a final summary on input closure if the output pipe remains open. The [client](../../src/cosi/execution/client.py) runs either child over trusted local pipes. The [encoders](../../src/cosi/execution/protocol.py) build the messages. This is an internal test protocol.

| Operation | Effect |
| --- | --- |
| `open` | Bind one session, resource, generation, space ID, ordered joint limits in radians, hold cap, authorization horizon, reserve and optional mock stop latency for the process lifetime. |
| `heartbeat` | Renew supervision for this session, resource and generation. |
| `receive` | Validate the command. Reserve one pending slot. A running hold can coexist with one pending target. |
| `advance` | Expire queued work, finish a due hold or consider one pending start. Return at most one transition per call. Repeat the timestamp for a second transition. |
| `cancel` | Withdraw one command in the current generation. For a running hold, request a stop if enabled. |
| `retire` | Install the next generation and discard queued work. A running hold blocks new work. After observing the hold end, repeat retirement for that generation to obtain confirmation. |
| `inspect` | Return full commands in start order to the test observer. The supervisor cannot infer these starts from delivery alone. |

Supply a nondecreasing `now_ns` on heartbeat, receive, advance, cancel and retire. IDs, generations and nanoseconds are unsigned 64-bit integers. Start at or after `not_before_ns` only if the entire hold fits by `expires_ns`. With a 20 ms hold and expiry at 100 ms, 80 ms is valid, 81 ms leaves too little time and 100 ms is expired.

Use increasing IDs across owners in a session and resource. Once received, an identical delivery returns `duplicate`. Changed content for that ID returns `conflict`. Neither queues work. A lost start report leaves the supervisor’s evidence unknown until an execution report arrives. Start history and deduplication live in memory for one short trial. Live restart and authenticated transport remain open.

## Individual cancellation

Use `cancel_request(cell, actor, command)` with the supervisor’s original authorized command. The actor must still own that subsystem in the same session and generation. The trusted local transport carries the session, resource, generation and ID. Add `now_ns` only for scripted execution.

| Pack state when it processes cancellation | Reply and effect |
| --- | --- |
| In flight or waiting in the pending slot | `cancelled_before_start` removes the pending target if present. The pack remembers its ID and refuses delayed deliveries. Retries return the same result within the generation. |
| Running, default | `already_running` leaves the hold in progress. Wait for completion or overrun. |
| Running, preemption enabled | `cancelling` acknowledges a request. The command still occupies the running slot. |
| Previously accepted and finished or expired | `already_terminal` leaves the recorded outcome unchanged. This reply alone cannot tell the supervisor whether the action ever started. |
| Wrong session, resource or generation | Refuse without changing any target. |

A cancellation concerns one ID. Other commands keep their slots and the current owner retains control. Only retirement can establish a generation change. The scheduler processes due transitions before live requests. An earlier send time alone cannot win a race with a start. Missing replies leave the last observed evidence unchanged.

Cancellation records live in memory until generation retirement. The mocks trust the supervisor to issue IDs, scope requests and keep sessions short. Cancellation before receipt cannot authenticate the original command independently. Persistent recovery and long-running memory limits remain open.

## Active preemption

Set `preempt_latency_ns` on `open_session` to simulate how long a controller takes to stop. Zero or omission lets running work finish. A positive value schedules a wake that many nanoseconds after the pack first accepts a stop. Neither a command nor its cancellation can set the latency. Retries never postpone the wake. The full hold and reserve must still fit at admission and start.

In the [shared traces](../../tests/fixtures/preemption.json), 42 starts at 0 and should finish at 4 ms. A cancellation at 1 ms with a 1 ms stop delay yields `cancelling`. At 2 ms the pack can observe `preempted` and then consider queued 43. It rechecks 43 against its own window. Until the pack observes the end, 43 cannot start.

The scheduler wakes for the earliest of a stop, normal finish and pending expiry. Only an observed end strictly before the nominal finish counts as `preempted`. At or after that finish, the result is `completed` or, past the original cutoff, `overrun`. All three use the observation time. A lost end report can leave the supervisor at `cancelling`.

Retirement also requests a stop when enabled. It immediately discards queued work and blocks both generations while draining. Even after `preempted`, the supervisor needs a matching `retired` reply before granting control. The [handoff model](../../spec/Handoff.tla) represents the end of 42 without modeling how it ended. These mocks simulate a delay and provide no physical stopping guarantee.

## Local watchdog

Pass a positive `watchdog_timeout_ns` to `open_session` to require evidence of supervisor progress. Zero or omission preserves existing behavior. Until the first valid heartbeat, new commands receive `watchdog_unarmed`. Only a trusted supervisor that has made progress should send a heartbeat. A separate timer thread could keep renewing while the decision loop hangs.

Use `heartbeat(session, resource, generation, sequence, issued_ns)` from the [protocol module](../../src/cosi/execution/protocol.py). Supply `now_ns` only in scripted mode. Both processes use one monotonic clock. Sequence and issuance must both increase. A delayed message spends part of its own window in transit.

- The deadline is `issued_ns + watchdog_timeout_ns`. A future issue time or arithmetic overflow gives `invalid_heartbeat`. Old, repeated and already expired heartbeats give `stale_heartbeat`.
- At or beyond the current deadline, expiry wins over every renewal, release and retirement request. Scripted time advances on timed operations. Realtime wakes even when idle. The first observation records `watchdog_expired`, the actual time and the running and discarded IDs. Inspect `watchdog.deadline_ns` and `watchdog.trip` to separate the deadline from detection.
- Expiry discards the pending slot, blocks subsequent work and requests a stop if supported. Otherwise the current hold drains. The pack still reports the observed end. Neither a timeout nor a heartbeat changes ownership or extends a command's expiry.
- During retirement the existing deadline remains in force and renewal is blocked. Clean retirement disarms the timer. The new generation needs its own heartbeat. If expiry wins, even a late retirement retry cannot produce a confirmation. Recovery requires a fresh session and separately established authority. Restart reconciliation remains open.

In live mode, closing the input pipe triggers immediate `disconnected` handling unless the deadline has already passed. An enabled executor observes any active hold end before exiting. Its final `closed` summary includes the trip and, when applicable, the terminal event. Lost output leaves the observer without that evidence.

See the [16 scripted cases](../../tests/fixtures/watchdog.json) and [live trials](../decisions/0003-realtime-first.md#test-supervisor-loss). The [model](../../spec/Handoff.tla) checks ordering after expiry. It abstracts away heartbeats and clocks. A watchdog on the execution thread cannot monitor a frozen executor or guarantee a physical stop.

## Realtime execution

Pass `--realtime` to either executor or use `executor(binary, realtime=True)` in the client. Open the same session. Use the host monotonic clock for command windows. Omit `now_ns` from heartbeat, receive, cancel and retire. The worker rejects clock injection and external advance requests.

A receive can include a test-only `delay_ns` to hold the pending slot after receipt. A duplicate cannot change this release time. Expiry wakes the scheduler even when the pending command is delayed or another hold is running. When the scheduler wakes it checks the actual clock before starting. Without preemption, a running hold finishes at the first observed wake at or after its nominal end. Its completion can therefore be late even if its start was eligible.

Inspect returns the start history and a timestamped `events` list of autonomous starts, preemptions, completions, overruns and refusals. The scheduler runs independently of pipe reads. Inspection copies the history and can perturb execution. Take snapshots after short runs. See the [stress procedure](../decisions/0003-realtime-first.md#run-a-load-sweep).

## Independent controller

The [simulation harness](../../src/cosi/execution/simulation.py) starts a Python controller and either live executor in separate Linux processes. The default mock still executes holds locally. With `--realtime --controller PATH`, the executor uses a private Unix socket and requires a matching session configuration and independent timeout support. Failed negotiation gives `unsupported_controller`. There is no fallback to local execution.

1. **Dispatch.** The executor keeps the pending slot. It forwards just the eligible target with the original ID, scope, absolute window and hold. If supervision is enabled it includes the last permissible start boundary. The [controller](../../src/cosi/execution/controller.py) rechecks everything at arrival, including generation, duplicate IDs, limits and reserve. It never queues a successor.
2. **Execution.** An absolute Linux monotonic timer wakes the controller independently. The controller records the actual wake and any overrun. A lost stop request leaves the original bound in force. Watchdog expiry in the executor cannot force an earlier stop during a freeze.
3. **Evidence.** The executor polls at the expected end. The controller may still be running. The executor releases the running slot only on a terminal report. `occurred_at_ns` and `at_ns` record the controller event. `observed_at_ns` records receipt by the executor. The supervisor may inspect it later. Delayed observation alone cannot turn a timely finish into an overrun.
4. **Transfer.** Retirement discards upstream work and waits for the terminal report. A successful retry must also install the new generation on the controller before the executor confirms retirement. An uncertain exchange yields `controller_unknown` and blocks subsequent execution and transfer in that session. The independent test observer cannot authorize recovery.

The [live fixtures](../../tests/realtime/test_controller.py) exercise executor suspension, process death, lost and delayed messages, generation fencing and late controller wakes. The [contract tests](../../tests/contracts/test_controller.py) vary transit time and wake lateness without sleeping. All participants trust one host clock. The test socket, histories and fault injection are local and ephemeral. The controller shares the host and cannot enforce a physical deadline or protect against its own suspension.

### Controller transport

By default the executor opens a Unix stream for each exchange. Add `--persistent` after `--realtime --controller PATH` to keep the bound stream for the session, including generation changes. One request can be outstanding. Both paths use newline-delimited JSON with a 65,536-byte limit including the newline. Each reply must echo the executor's increasing `exchange_id`. This distinguishes successive polls for the same command. The separate test observer can request larger history snapshots.

Binding has a one-second budget. Each subsequent exchange has one monotonic deadline from encoding through reply decoding. `--exchange-us N` sets it to 1–1,000,000 µs, default 1,000,000. Receiving part of a frame never extends the deadline. Waiting can delay the executor's watchdog, cancellation and inspection. The controller still runs its own timer.

A timeout, broken stream, mismatched reply or impossible terminal time closes the link and leaves the session uncertain. An accepted command may still run. Neither executor reconnects or replays the command. A fresh socket cannot clear the uncertainty. See the [transport fixtures](../../tests/realtime/test_transport.py) and [measurement procedure](../decisions/0003-realtime-first.md#measure-connection-reuse).

### Asynchronous controller worker

Use `--realtime --controller PATH --persistent --async-ipc` with either executor. After binding, one worker thread handles socket exchanges. The scheduler alone updates execution state. It can process heartbeats, expire pending work and record stop requests while a reply is outstanding. Inspection shows the operation in `transport.in_flight`. The supervisor still sends one request at a time.

- **Dispatch.** An unacknowledged start occupies the execution slot. One successor may wait. Another receives `busy`. A cancellation during dispatch returns `cancelling` if preemption is enabled or `dispatching` otherwise. The start may already have happened.
- **Stop.** At most one exchange may use the stream. A stop can wait behind a delayed reply. A matching terminal report establishes how the hold ended. Watchdog expiry discards pending work and blocks future starts even if the controller later supplies evidence about the old command.
- **Retirement.** Retry `retire` with the same session, resource and generation. `draining` means earlier work is unresolved. `retiring` means controller confirmation is pending. Only a matching `retired` reply permits transfer. The old watchdog remains in force through the final retry. Expiry blocks confirmation even if the controller acknowledged retirement.

The [worker fixtures](../../tests/realtime/test_async_ipc.py) hold replies back to exercise those races. [Compare both modes](../decisions/0003-realtime-first.md#test-the-ipc-worker) under load and during delayed exchanges.

## Runtime stages and open boundaries

The five stages below are implemented for one bounded absolute joint target; multi-step trajectory budgets, cross-crash restart reconciliation and authenticated non-local transport remain open.

| Stage | Observable outcome |
| --- | --- |
| Submit | The kernel checks authority, resources, limits, and freshness. It refuses with a reason or proposes approval. |
| Commit | The shell records the input, decision, and budget reservation together. If the write is uncertain, dispatch stays blocked pending recovery. |
| Dispatch | After the write, the shell rechecks session, owner, generation, state, and time. It records whether it sent or suppressed the command. |
| Start | The pack checks ownership generation, expiry, and duplicates at the last point where it can prevent a start. Queued work remains subject to these checks. |
| Report | The record distinguishes receipt, start, and completion. Missing evidence leaves execution unknown. |

A deadline is exclusive. At tick 100, a command with deadline 100 has expired. Delivery never extends the deadline.

Within one session, an identical retry by the same caller returns the recorded decision and current evidence. Reusing the request ID with different content is a conflict. A lost reply alone never authorizes another start. Every planned episode binds its journal and observer evidence to `run.json` via a SHA-256 session ID (`tests/contracts/test_integrity.py`) so mixed sessions or modified assignments fail rescoring.

## Ownership transfer

In the proposed shared-robot trial, A and B use different interfaces to the same arm. Both requests resolve to one resource before arbitration. C retains read access to the camera throughout the transfer. The current model covers the two owners only.

A **generation** identifies one period of ownership. The [TLA+ model](../../spec/Handoff.tla) starts with A's request 42 in flight under generation 7.

| Event | Result |
| --- | --- |
| The supervisor revokes A. | The supervisor expects generation 8 for this arm. B waits. Request 42 can still start before the pack learns of revocation. |
| The pack installs generation 8. | It rejects further arrivals from generation 7. Any running work must end before the pack confirms retirement. |
| A delayed confirmation for generation 7 arrives. | Record it as stale. It cannot authorize B or undo a valid confirmation for 8. |
| The supervisor receives confirmation for 8. | A fresh request from B can succeed. If this report is lost, B stays blocked. |
| Request 42 arrives after the grant. | The pack rejects 42 because it carries generation 7. |
| B's valid request 43 reaches the pack. | The mock starts 43. |

The [cell](../../src/cosi/kernel/resources.py) checks the report’s session and selects the named subsystem. The [handoff kernel](../../src/cosi/kernel/step.py) compares the installed generation with that subsystem’s pending target. A gripper report for 8 cannot confirm the arm, even if both are waiting for 8. The future shell must authenticate the reporting pack and verify which subsystems it may speak for.

An allowed access check answers who may use an interface now. Command validation, dispatch and evidence of motion remain separate.

**Python boundary case.** A report ahead of the target blocks the pending transfer, even if a matching report arrived earlier. A subsequent report for the target cannot clear that block. The model covers only generations 7 and 8. Recovery after a disagreement remains open.

For this ordering, both mock processes record exactly one start, `[43]`. If 42 arrives before invalidation and starts, it must end before B takes control.

The [model checks](verification.md#check-the-handoff) cover the handoff. The scripted tests exercise deadlines and duplicate deliveries separately. The optional journal preserves supervisor evidence. The mock has no restart protocol.
