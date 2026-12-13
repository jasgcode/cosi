# COSI

COSI explores how agents can share control of a robot while the world keeps moving. This checkout starts with a small, executable TLA+ specification of an arm changing hands. It contains no robot driver.

The [architecture](docs/architecture.md) explains how the proposed runtime fits together. The [command lifecycle](docs/reference/command-lifecycle.md) follows a delayed request through a handoff.

See [Contributing](CONTRIBUTING.md) for the jj and GitHub review workflow.

## Check the handoff

Use Pixi and [TLX v0.3.0](https://github.com/tlaplus-x/tlx/releases/tag/v0.3.0) on Linux x86-64. Put the TLX executable on your PATH. The release archive is `tlx-x86_64-unknown-linux-gnu-v0.3.0.tar.gz`. Its SHA-256 is `02f8158864a0c9dd3796ba0d02ffbd37e46a3853830409ca76bb25212140c534`. The recipes verify the extracted binary separately. No JVM or Rust compiler is required.

Run the commands below from the repository root. Pixi supplies Python 3.14 and just. The [CI workflow](.github/workflows/check.yml) runs the same locked checks on pushes to main and pull requests.

```sh
pixi install --locked
pixi run --locked just check
```

Use these focused commands when troubleshooting or [editing the model](spec/AGENTS.md).

| Command | Purpose |
| --- | --- |
| `pixi run --locked just verify-tlx` | Check the installed executable against the digest in the [justfile](justfile). |
| `pixi run --locked just model` | Check only the normal invariants. |
| `pixi run --locked just controls` | Verify the three expected counterexamples. |

The full `check` recipe runs the [handoff model](spec/Handoff.tla) and all three controls. Expect exit code 0.

1. **Normal handoff.** A's request 42 is in flight when the supervisor can revoke A. After the pack invalidates A's generation, it rejects delayed arrivals and waits for any running work to end before reporting retirement. A lost report leaves B blocked. TLX should find no violation of the [three invariants](spec/Handoff.cfg).
2. **Broken handoff.** [Disable the generation check](spec/HandoffBroken.cfg). Request 42 can start after the pack reports retirement. TLX must find a state where B owns the arm while A's request is running.
3. **Successful transfer.** Ask TLX to check the deliberately false claim that request 42 can never be rejected while B's request 43 has started. A counterexample shows the model permits a successful handoff. A design that blocks every request would fail this check.
4. **Lost report.** The third control asks TLX to disprove `NoLostReport`. Its counterexample shows that losing the report is possible. The normal invariant `GrantNeedsConfirmation` prevents granting B ownership without confirmation.

To see the broken sequence, run the following from the repository root. The expected exit code is 12.

```sh
tlx check spec/Handoff.tla -config spec/HandoffBroken.cfg -workers 1 -interp
```

## Limits

The model covers one arm, two owners and one delayed request. Revocation at the supervisor and invalidation at the pack are separate events. Request 42 can still start between them. The model checks event ordering only. It has no clock, braking dynamics, retries or restart behavior. Physical timing requires separate measurement.
