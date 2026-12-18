# Streaming observations

How old is the input when an action starts? The camera keeps publishing while a policy works on a fixed snapshot. Each result is a proposal. The supervisor still decides whether it can run.

```text
capture → bounded buffer → snapshot → one inference job → proposal
                                                             ↓
controller ← Python or Rust executor ← dispatch ← authorization
```

For a first two-camera example, [select wrist and overhead frames](../../packs/realsense/README.md#select-two-views-offline). The timing trials below use development tools in the checkout. They run separately from the [scripted experiment](../python.md).

## Select frames from several sources

A snapshot is the group of frames a policy sees together. **Age** is the time since capture. **Skew** is the difference between the newest capture times across sources. A wrist image and an overhead image can both be recent and still be too far apart to use together.

Use a shared `after` cursor only for sources with a common sequence counter. Both scalar and camera selection wait until each source's newest frame exceeds the cursor. They check gaps within each requested history, then age and skew across sources. FIFO selection requires one scalar stream. For independently numbered sources omit the shared cursor.

## Follow a frame

1. A trusted local producer publishes an immutable scalar frame to a declared observation interface. Sequence numbers increase per source. Capture and receipt use one monotonic clock. Regressions, conflicting repeats and capture after receipt are rejected.
2. Each reader selects from the retained frames without consuming another reader's data. The default picks the newest available input per source. Missing input, excess skew or a history gap beyond the configured limit prevents selection. Compare age and skew using the newest frame of each source. Older frames provide context.
3. The supervisor records the actor, session and control generation before submitting a job. The policy receives only the snapshot. Capture can overwrite the buffer while the snapshot remains unchanged.
4. On return, recheck read access, session, ownership, generation, timing and the proposed joint target. The command expires at the earlier of the snapshot deadline and the [authorization limit](command-lifecycle.md#bounded-execution). Existing executor checks still apply at start.

Pass the same `Requirements` to the buffer selector and to `Cell(..., observation_requirements=requirements)`. The tracking experiment sets this from `freshness_ms`. The cell keeps these requirements across ownership changes and journal replay. For custom cells without requirements, the caller remains responsible for the source list, history, skew and age limit.

Both `prepare` and proposal authorization require at least one frame. Every frame must use the monotonic clock and satisfy `capture ≤ receipt ≤ selection`. Receipt exactly at selection is valid. Within a source, sequence numbers must increase and timestamps cannot go backwards. An invalid snapshot produces no command ID.

With requirements set, the snapshot must include exactly the requested sources and history length. The supervisor rechecks gaps and skew and computes the latest allowed deadline from the oldest of the latest captures. A proposal can shorten that deadline. Extending it returns `invalid_freshness`. These checks assume a trusted producer supplies the original frame contents and timestamps.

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

When inference takes longer than one camera period, a **FIFO** queue builds hidden staleness because each completed job pulls an older queued frame until the buffer ages out. **Latest** bounds observation age at the cost of skipping intermediate frames, while **history** preserves bounded recent context when velocity or motion matters.

The [harness](../../performance/cosi_perf/stream_stress.py) emits JSON lines. Scripted runs require identical summaries from both executors. Live runs use a Python capture thread, a simulated inference delay and an independent controller over persistent asynchronous IPC. Both runs use the same Python observation path. The live benchmark waits for each result in the trial driver. It does not measure a concurrent operator's response time.

Defaults are eight frames per source, 250 ms freshness, 1 ms delivery, a 1 ms hold and an 8 ms authorization horizon. These are experiment settings. The mock has no physical robot, camera images or learned model.

Read age at actual start alongside starts, refusals, unused frames and missed reversals. The target changes direction once a second. Response measures time to the first change in the correct direction using post-turn input before the next turn or trial end. Tracking error averages absolute error in radians every millisecond, including periods with no starts. For scoring, use zero initially and retain the last started target between updates. This approximates setpoint tracking only.

See the [input examples](../../tests/fixtures/observations.json), [authorization regressions](../../tests/contracts/test_policy.py) and [worker and timing tests](../../tests/realtime/test_streaming.py).

## Camera buffers

The camera experiment feeds a Python consumer from either a [Python pool](../../src/cosi/execution/camera.py) or a [Rust pool](../../crates/cosi-camera/src/lib.rs) loaded through PyO3. Each can copy the selected image or lend a read-only view. Capture always copies staging bytes into a preallocated slot. Only the second copy varies. Camera data stays in process and the existing executor protocol carries commands.

### Hold a frame during inference

1. Declare a fixed layout for each observation source. The pool checks width, height, RGB8 or 16-bit depth encoding and row stride, including padding. It preserves the optical frame and byte order. One image can occupy up to 64 MiB and the pools together up to 512 MiB. Consumer copies and driver memory are extra.
2. Call `publish(frame, pixels)`, or reserve a slot and commit or abort the ticket exactly once. Capture fills the slot outside the metadata lock. An unfinished write stays invisible. If the latest complete image and active leases leave no reusable slot, capture returns `full`. It never waits for a reader to finish inference.
3. Call `select(actor, requirements, now_ns)`. The bank checks reader access, receipt, history, gaps, skew and freshness together. A successful selection holds one grant for the actor across all requested sources. A frame reference belongs to one bank, session, source, slot and reuse counter. It conveys no control authority.
4. Release each `image.pixels` after the last read. A derived view keeps its grant alive even if the parent has been released. With borrowing, that also keeps the slot pinned. With copying, the consumer owns a separate immutable image. After cancellation the callback or an asynchronous transfer may still need the pixels. Keep the view until that read finishes.

A stalled borrower and two slots illustrate the trade-off. The reader holds frame 1. The camera publishes frame 2. It must drop frame 3 to keep both earlier images intact. With a third slot, capture can alternate between the two unpinned slots. Borrow read-only views for short, bounded inference steps to avoid a second full-frame copy; choose copy mode for slow readers or recorders whose retention could exhaust the pool. Keep any future PyTorch or CUDA staging optional and outside the decision kernel: never expose a shared read-only camera slot as a writable tensor alias without either a staged copy or an explicit transfer-completion lease. See the [shared traces](../../tests/fixtures/camera.json) and [tests](../../tests/realtime/test_camera.py).

### Compare the four configurations

```sh
pixi run --locked just camera --count 100 --scene pair depth front dual
pixi run --locked just camera --scene pair dual pressure burst depth front --ms 1500 --cost 5 100 --repeats 2
pixi run --locked just camera --scene pair dual burst --metadata --repeats 2
pixi run --locked just camera --scene dual --cost 300 --repeats 2
pixi run --locked -e profile just camera-profile
```

The [driver](../../performance/cosi_perf/camera_stress.py) builds on the release extension. Each configuration runs in a fresh process. The second repetition reverses order. With `--count`, the driver compares the digest and counts for the same sequence across all four configurations. Live trials use synchronized synthetic sources, one capture thread, a simulated policy delay, one Python executor and the independent controller. Age starts at scheduled capture and ends at the recorded command start. The driver checks start IDs against the controller and requires the hold to fit in the 250 ms freshness window.

| Scene | Input | Slots per source |
| --- | --- | ---: |
| pair | Two 640 × 480 RGB8 streams, 30 Hz | 8 |
| depth | RGB8 and 16-bit depth at 640 × 480, 30 Hz | 8 |
| front | One 1920 × 1080 RGB8 stream, 30 Hz | 8 |
| dual | Two 1280 × 720 RGB8 streams, 60 Hz | 8 |
| burst | Same pair at 240 Hz | 8 |
| pressure | Two 640 × 480 RGB8 streams at 60 Hz with a second reader stalled for half the trial | 2 |

Fill time includes generation and the source checksum. Publication covers one image. Acquisition covers the entire selected set. The consumer checks each CRC after its delay. `--metadata` skips both CRCs and still fills, publishes and acquires the buffers. Check drops by cause, starts, refusals and age together. `peak_pinned_bytes` counts distinct slots held by consumers. RSS and CPU measurements cover the trial process, including Python, and exclude the executor and controller children.

[Camera profiling](../../performance/cosi_perf/camera_profile.py) replays 512 pairs per pass. Scalene samples all four paths. Callgrind counts instructions inside matching PyO3 methods for the two Rust configurations. Read the text reports in the printed directory under `target/profiles/`. Instruction counts depend on instrumentation and the memory copy implementation. Compare timing only in uninstrumented trials. These experiments exclude real cameras, device transfers, tensor conversion and learned inference.
