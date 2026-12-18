# 0004. Use a small typed action IR

**Status** Implemented for one bounded absolute joint target in [actions.py](../../src/cosi/kernel/actions.py) and [codecs.py](../../src/cosi/kernel/codecs.py). See [One bounded action](../implementation-decision-tree.md#one-bounded-action).

## Decision

A policy often emits a numeric tensor row while another client sends a named joint message for the same arm. Two identical arrays can specify completely different moves if one holds absolute angles and the other holds increments, and silently dropping velocity fields changes a trajectory’s path. **What matters is what the values mean, how long they apply, and which resource they affect.**

COSI translates incoming requests into a small, versioned, typed intermediate representation (`JointSpace` and `JointTarget`) before authorization while keeping native frontends (`decode_tensor`/`encode_tensor` and `decode_native`/`encode_native`) thin and lossless.

- **Versioned space contract.** The supervisor supplies an immutable `JointSpace` fixing the interface, resource, ordered joints, position limits in radians, and maximum hold duration. Callers reference that space ID and cannot redefine its limits or units.
- **Preserve original evidence.** Each decoded result keeps a read-only snapshot of the caller’s original input alongside the canonical `JointTarget`, preserving original joint names and ordering.
- **Refuse lossy or ambiguous mappings.** Codecs raise `ActionError` on unknown fields, missing conversion context, wrong units, duplicate or unknown joint names, nonfinite values, irreversible float conversions, or out-of-range targets and holds. A positions-only adapter must never quietly discard velocity or trajectory fields.
- **Keep conversion separate from authority.** Decoding checks structure and bounds; `check_action` checks space identity, resource resolution, and current ownership separately.

## Alternatives considered

| Approach | Benefit | Why rejected for v0 |
| --- | --- | --- |
| Pairwise client-to-pack adapters | Minimal conversion per matched pair | Every client/backend pair must re-implement units, limits, and evidence; semantics drift silently. |
| One flattened numeric array | Compact wire format | Joint order, units, interpolation, and hold meaning leak into implicit conventions. |
| **Small typed IR with native frontends** | Shared checks, comparable records, and independent replacement of clients or packs | Every new operation needs explicit specification, translation tests, and version support. |
| Extensible executable dialects upfront | Expresses specialized controllers immediately | Multiplies trusted validation surface, compatibility matrix, and replay burden before the core loop is proven. |

## Verification rule

Always assert intermediate values per joint name alongside end-to-end round trips. Two buggy converters that both ignore `joint_names` can pass `encode_tensor(decode_native(encode_native(action, joint_names=...))) == original_row` while sending the wrong target to every joint. The [action tests](../../tests/kernel/test_actions.py) verify per-joint alignment across reordered fixtures and Hypothesis inputs.

## Cost and reason to revisit

Only a single bounded absolute joint hold is represented today. Extending COSI to multi-sample trajectories, timed waypoints, Cartesian poses, or velocity/effort controllers requires adding explicit versioned IR types and pack capability checks rather than passing unvalidated native payloads through the kernel. See [Pack design](../reference/pack-design.md#check-compatibility).
