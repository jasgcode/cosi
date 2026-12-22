# Developer commands and model checks

Use this reference when changing COSI. For a first experiment, follow [Getting started](../index.md). For the differences between `quick`, `check` and `full-matrix`, see [the verification suite](../../CONTRIBUTING.md#run-the-verification-suite).

## Check the handoff

Use Pixi and [TLX v0.3.0](https://github.com/tlaplus-x/tlx/releases/tag/v0.3.0) on Linux x86-64. Put the TLX executable on your PATH. The release archive is `tlx-x86_64-unknown-linux-gnu-v0.3.0.tar.gz`. Its SHA-256 is `02f8158864a0c9dd3796ba0d02ffbd37e46a3853830409ca76bb25212140c534`. The recipes verify the extracted binary separately. Install [rustup](https://rustup.rs/) for the full suite. The first Cargo command installs the version pinned in [rust-toolchain.toml](../../rust-toolchain.toml). TLX runs without a JVM.

Run the commands below from the repository root. Pixi supplies Python 3.14 and just. The [CI workflow](../../.github/workflows/check.yml) runs the same locked checks on pushes to main and pull requests.

```sh
pixi install --locked
pixi run --locked just check
```

The full check runs Ruff, ty, Tach, Rust checks, pytest with the Hypothesis CI profile, and TLX. See the [verification guide](../../CONTRIBUTING.md#run-the-verification-suite) for the rules and [model guide](../../spec/AGENTS.md) for the expected counterexamples.

## Command reference

| Command | Purpose |
| --- | --- |
| `pixi run --locked just quick` | Check the kernel, scripted execution on Python and Rust, policy, replay and experiment planning during local edits. |
| `pixi run --locked just format` | Sort imports and format Python and Rust files in place. |
| `pixi run --locked just lint` | Check formatting and lint rules without changing files. |
| `pixi run --locked just types` | Check source and tests with ty. |
| `pixi run --locked just boundaries` | Check Python module dependencies with Tach. |
| `pixi run --locked just rust` | Run rustfmt, Clippy and Rust unit tests. |
| `pixi run --locked just execution` | Replay the [protocol](../implementation-decision-tree.md#execution-protocol) and [execution limits](./command-lifecycle.md#bounded-execution) against both processes. |
| `pixi run --locked just full-matrix` | Run all backend and camera combinations, including journal and supervisor scenarios that leave the executor idle. |
| `pixi run --locked just realtime` | Check independent starts, expiry, duplicates, retirement and stall accounting. |
| `pixi run --locked just replay path/to/trial.sqlite` | Check recorded decisions offline and report the first divergence. |
| `pixi run --locked just durable` | Compare memory, strict SQLite and [grouped evidence](./command-lifecycle.md#grouped-evidence) on both live executors. |
| `pixi run --locked just storage --matrix --count 200` | Measure [approval latency under storage load](../decisions/0003-realtime-first.md#storage-load) on both live executors. |
| `pixi run --locked just stress` | Compare fixed holds and time reserves in the optional [load sweep](../decisions/0003-realtime-first.md#run-a-load-sweep) against Python and release Rust. |
| `pixi run --locked just test` | Run pytest including both executors. Append `tests/kernel -vv` for just the kernel without Cargo. |
| `pixi run --locked just verify-tlx` | Check the installed executable against the digest in the [justfile](../../justfile). |
| `pixi run --locked just model` | Check only the normal invariants. |
| `pixi run --locked just controller --mode freeze` | Suspend each executor while a separate controller enforces the command lifetime. |
| `pixi run --locked just controller --mode load --transport both --metrics` | [Compare inline execution, fresh sockets and session reuse](../decisions/0003-realtime-first.md#measure-connection-reuse). |
| `pixi run --locked just async-ipc --mode heartbeat` | [Compare synchronous and asynchronous IPC](../decisions/0003-realtime-first.md#test-the-ipc-worker) with delayed controller replies in Python and Rust. |
| `pixi run --locked just stream --rates 60 --costs 100` | [Compare four observation strategies](./observation-streaming.md#compare-policies) against both executors. Add `--live` for wall-clock timing. |
| `pixi run --locked just camera --scene dual` | [Compare camera buffers](./observation-streaming.md#camera-buffers) with copied and borrowed images in Python and Rust. |
| `pixi run --locked -e profile just camera-profile` | [Profile the four camera configurations](./observation-streaming.md#compare-the-four-configurations) on identical images. |
| `pixi run --locked -e profile just profile` | [Profile both executors](../../CONTRIBUTING.md#profile-the-executors) with Scalene and Callgrind on one verified input trace. Optional. |
| `pixi run --locked just watchdog --mode stall` | Compare local watchdog responses to supervisor stalls in Python and release Rust. |
| `pixi run --locked just controls` | Verify the six expected counterexamples. |
| `pixi run --locked just docs-examples` | Test the selected guide examples and doctests. |
| `pixi run --locked just docs-check` | Run `docs-examples` and build the Starlight site with link validation. |
| `pixi run --locked just docs` | Build and preview the searchable documentation site at `http://127.0.0.1:8793/`. |

## Interpret the TLX results

The [handoff model](../../spec/Handoff.tla) must satisfy the normal invariants and expose all six control cases. The full check exits 0 on success.

**Normal handoff.** A's request 42 is in flight when the supervisor can revoke A. After the pack invalidates A's generation, it rejects delayed arrivals and waits for any running work to end before reporting retirement. B needs the report confirming generation 8. A delayed report for 7 cannot authorize B or cancel a valid confirmation. TLX should find no violation of the [five invariants](../../spec/Handoff.cfg).

The following six controls deliberately ask TLX to find a counterexample. A counterexample here means the check worked.

1. **Broken handoff.** [Disable the generation check](../../spec/HandoffBroken.cfg). Request 42 can start after the pack reports retirement. TLX must find a state where B owns the arm while A's request is running.
2. **Successful transfer.** Ask TLX to check the deliberately false claim that request 42 can never be rejected while B's request 43 has started. A counterexample shows the model permits a successful handoff. A design that blocks every request would fail this check.
3. **Lost report.** The third control asks TLX to disprove `NoLostReport`. Its counterexample shows that losing the report is possible. The normal invariant `GrantNeedsConfirmation` prevents granting B ownership without confirmation.
4. **Delivery during transfer.** After revocation but before the pack invalidates generation 7, TLX must find a state where request 42 is still in flight and can start on the next transition.
5. **Stale report.** TLX must find a path where the supervisor receives a report for 7, refuses B, receives confirmation for 8 and grants B’s fresh request. This is the fifth [shared case](../../tests/fixtures/handoff.json).
6. **Watchdog expiry.** TLX can expire supervision while generation 8 is installed and 42 is still running. After expiry neither command can start and the pack cannot issue a fresh confirmation.

The [trace test](../../tests/test_model_traces.py) replays these six counterexamples through the Python kernel and compares its owner and grant decisions with the model after every step. It covers the supervisor's rules. The pack's actions change only the model.

To see the broken sequence, run the following from the repository root. The expected exit code is 12.

```sh
tlx check spec/Handoff.tla -config spec/HandoffBroken.cfg -workers 1 -interp
```

## Limits

The model covers one arm, one session, one transfer, one delayed request and at most one stale report. It assumes a trusted pack. Reports ahead of generation 8 and session changes are outside the model. Revocation at the supervisor and invalidation at the pack are separate events. Request 42 can still start between them. The model checks event ordering only. It has no clock, braking dynamics, retries or restart behavior. Physical timing requires separate measurement.
