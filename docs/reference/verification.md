# Developer commands and model checks

Set up your tools, find a command or read a model result. To decide which checks a change needs, see [Contributing](../../CONTRIBUTING.md#run-the-verification-suite).

## Check the handoff

The full suite runs on Linux x86-64. Install these first:

- [Pixi](https://pixi.sh/) supplies Python 3.14, just and the Python tools.
- [rustup](https://rustup.rs/) installs the Rust version pinned in [rust-toolchain.toml](../../rust-toolchain.toml) the first time you use Cargo.
- [TLX v0.3.0](https://github.com/tlaplus-x/tlx/releases/tag/v0.3.0) checks the handoff model. Download `tlx-x86_64-unknown-linux-gnu-v0.3.0.tar.gz`, check that its SHA-256 is `02f8158864a0c9dd3796ba0d02ffbd37e46a3853830409ca76bb25212140c534`, then put the `tlx` executable on your PATH.

From the repository root, run:

```sh
pixi install --locked
pixi run --locked just check
```

The check exits 0 when the Python, Rust and model checks all pass. [CI](../../.github/workflows/check.yml) runs the same command.

## Command reference

Put `pixi run --locked` before each command.

### Everyday checks

| Command | What it does |
| --- | --- |
| `just quick` | Runs the fast tests for use while editing. |
| `just check` | Runs `lint`, `types`, `boundaries`, `rust`, `test`, `model` and `controls`. |
| `just full-matrix` | Runs pytest on every backend and camera combination. |
| `just test` | Runs pytest. Add a path such as `tests/kernel` to narrow it, or `-k stale_confirmation` for one case. |
| `just format` | Formats Python and Rust and sorts imports. |
| `just lint` | Checks formatting and lint rules without changing files. |
| `just types` | Checks types with ty. |
| `just boundaries` | Checks which modules may import each other. |
| `just rust` | Runs rustfmt, Clippy and the Rust unit tests. |
| `just execution` | Runs the [protocol](../implementation-decision-tree.md#execution-protocol) and [time limit](./command-lifecycle.md#bounded-execution) tests on both executors. |
| `just realtime` | Runs the tests that use a live clock. |
| `just model` | Checks the handoff model. |
| `just controls` | Checks that TLX finds the six expected counterexamples. |
| `just verify-tlx` | Checks that you have the expected TLX executable. |

### Documentation and saved runs

| Command | What it does |
| --- | --- |
| `just docs-examples` | Runs the examples in the guides. |
| `just docs-check` | Runs the examples, builds the site and checks its links. |
| `just docs` | Builds the site and serves it at `http://127.0.0.1:8793/`. |
| `just docs-dev` | Serves the site with live reload. |
| `just replay path/to/trial.sqlite` | Repeats recorded decisions offline and reports the first difference. |
| `just rescore path/to/episode` | Scores a saved episode again. |

### Optional measurements

These measure timing on your machine. CI doesn't run them.

| Command | What it compares |
| --- | --- |
| `just stress` | Fixed holds and [time reserves](../decisions/0003-realtime-first.md#run-a-load-sweep). |
| `just durable` | Memory, SQLite and [grouped evidence](./command-lifecycle.md#grouped-evidence). |
| `just storage --matrix --count 200` | Approval delay under [storage load](../decisions/0003-realtime-first.md#storage-load). |
| `just controller --mode freeze` | Command lifetime while an executor is suspended. |
| `just controller --mode load --transport both --metrics` | [Fresh and reused connections](../decisions/0003-realtime-first.md#measure-connection-reuse). |
| `just async-ipc --mode heartbeat` | [Synchronous and asynchronous messages](../decisions/0003-realtime-first.md#test-the-ipc-worker). |
| `just watchdog --mode stall` | Watchdog responses when the supervisor stalls. |
| `just stream --rates 60 --costs 100` | [Four observation strategies](./observation-streaming.md#compare-policies). Add `--live` for real time. |
| `just camera --scene dual` | [Copied and borrowed camera images](./observation-streaming.md#camera-buffers). |

## Profile the executors

Profile only when a repeatable workload points to CPU cost. Run the workload first, then the profiler:

```sh
pixi run --locked just stream --live --rates 60 --costs 100
pixi run --locked -e profile just profile
```

The profiler replays the same scripted commands on both executors and prints a new directory under `target/profiles/`. `scalene.txt` shows where Python spends CPU time. `callgrind.txt` counts Rust instructions. The two use different units, so compare each report only with earlier runs of the same executor.

After a change, repeat the original workload without the profiler. Keep reports local because they can contain source code and paths. For cameras, use `just camera-profile` and see [the four configurations](./observation-streaming.md#compare-the-four-configurations).

## Interpret the TLX results

TLX tries every order of events in the [handoff model](../../spec/Handoff.tla). The normal model must satisfy its [five invariants](../../spec/Handoff.cfg).

The controls then make six false claims. TLX must disprove each one, which shows that the model still includes the cases we care about. **For a control, a counterexample means the check worked.**

| Control | What TLX must find |
| --- | --- |
| `NoOldWorkAfterGrant`, with the [generation check off](../../spec/HandoffBroken.cfg) | B owns the arm while A's request 42 is running. |
| `NoSuccessfulHandoff` | The pack rejects 42 and B's request 43 starts. |
| `NoLostReport` | The retirement report can go missing. |
| `NoStartInRevocationGap` | 42 can still start after A is revoked, until the pack installs generation 8. |
| `NoGrantAfterStaleRefusal` | B is refused after a report for 7, then granted control after confirmation for 8. |
| `NoExpiryDuringTransfer` | The watchdog can expire while 42 is still running under generation 8. |

The [trace test](../../tests/test_model_traces.py) replays these six counterexamples through the Python kernel. After every step it compares the owner and the grant decision with the model. The pack's actions change only the model, so other tests cover the executors.

To see the broken handoff, run this command. Expect exit code 12.

```sh
tlx check spec/Handoff.tla -config spec/HandoffBroken.cfg -workers 1 -interp
```

## Limits

The model covers one arm, one session, one transfer, one delayed request and at most one stale report. It trusts the pack. It leaves out reports for generations above 8, session changes, retries, restarts and braking.

It checks the order of events and has no clock. Measure physical timing separately.
