# Streaming observations

How old is the input when an action starts? The camera keeps publishing while a policy works on a fixed snapshot. Each result is a proposal. The supervisor still decides whether it can run.

```text
capture → bounded buffer → snapshot → one inference job → proposal
                                                             ↓
controller ← Python or Rust executor ← dispatch ← authorization
```

## Follow a frame

1. A trusted local producer publishes an immutable scalar frame to a declared observation interface. Sequence numbers increase per source. Capture and receipt use one monotonic clock. Regressions, conflicting repeats and capture after receipt are rejected.
2. Each reader selects from the retained frames without consuming another reader's data. The default picks the newest available input per source. Missing input, excess skew or a history gap beyond the configured limit prevents selection. Compare age and skew using the newest frame of each source. Older frames provide context.
3. The supervisor records the actor, session and control generation before submitting a job. The policy receives only the snapshot. Capture can overwrite the buffer while the snapshot remains unchanged.
4. On return, recheck read access, session, ownership, generation, timing and the proposed joint target. The command expires at the earlier of the snapshot deadline and the [authorization limit](command-lifecycle.md#bounded-execution). Existing executor checks still apply at start.

For example, a frame captured at 100 ms with a 30 ms age limit goes stale at 130 ms. A proposal issued at 125 ms with an 8 ms authorization horizon expires at 130 ms. Delivery at 130 ms is already too late. Supervisor heartbeats cannot refresh a camera.

The [worker](../../src/cosi/execution/streaming.py) accepts one outstanding job per supervisor. Poll with `take()` while handling other events. Cancellation suppresses the result. A hung callback still occupies its slot. The experiment uses trusted in-process objects and keeps per-trial evidence in memory.

## Compare policies

```sh
pixi run --locked just stream --rates 30 60 120 --costs 5 100 200 500 --ms 6000 --repeats 2
pixi run --locked just stream --rates 60 --costs 100 --delay-ms 9
pixi run --locked just stream --live --rates 120 --costs 20 --ms 2000 --drop-every 3 --freshness-ms 75
```

| Mode | Input when the policy is ready |
| --- | --- |
| serial | Wait for a new capture after the previous result or terminal report. |
| fifo | Take the oldest fresh unseen frame. A full buffer evicts its oldest entry. |
| latest | Take the newest unseen frame. Intermediate frames may go unused. |
| history | Use the latest pair within two periods to extrapolate to inference completion. This changes the predictor as well as the input. |

The [harness](../../src/cosi/execution/stream_stress.py) emits JSON lines. Scripted runs require identical summaries from both executors. Live runs use a Python capture thread, a simulated inference delay and an independent controller over persistent asynchronous IPC. Both runs use the same Python observation path. The live benchmark waits for each result in the trial driver. It does not measure a concurrent operator's response time.

Defaults are eight frames per source, 250 ms freshness, 1 ms delivery, a 1 ms hold and an 8 ms authorization horizon. These are experiment settings. The mock has no physical robot, camera images or learned model.

Read age at actual start alongside starts, refusals, unused frames and missed reversals. The target changes direction once a second. Response measures time to the first change in the correct direction using post-turn input before the next turn or trial end. Tracking error averages absolute error in radians every millisecond, including periods with no starts. For scoring, use zero initially and retain the last started target between updates. This approximates setpoint tracking only.

See the [input examples](../../tests/fixtures/observations.json) and [worker and timing tests](../../tests/realtime/test_streaming.py).
