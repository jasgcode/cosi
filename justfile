# Use the pinned Linux x86-64 TLX release in local runs and CI.
verify-tlx:
    @echo "9d8ee5f36185d9e112a02c1ca28a94f58c62586e138d5c7121aa5736d3fbe2d5  $(command -v tlx)" | sha256sum --check --status - || { echo 'Expected TLX v0.3.0 for Linux x86-64. See README.md.' >&2; exit 1; }

model: verify-tlx
    tlx check spec/Handoff.tla -config spec/Handoff.cfg -workers 1 -interp

# Each control must fail for the intended reason, not just return nonzero.
controls: verify-tlx
    #!/usr/bin/env bash
    set -euo pipefail
    expect_violation() {
        local invariant="$1" result status=0
        shift
        result=$(tlx check spec/Handoff.tla -workers 1 -interp "$@" 2>&1) || status=$?
        if [[ "$status" != 12 || "$result" != *"Invariant $invariant is violated."* ]]; then
            printf '%s\n' "$result" >&2
            exit 1
        fi
        printf 'Found expected counterexample to %s\n' "$invariant"
    }
    expect_violation NoOldWorkAfterGrant -config spec/HandoffBroken.cfg
    expect_violation NoSuccessfulHandoff -config spec/Handoff.cfg -inv NoSuccessfulHandoff
    expect_violation NoLostReport -config spec/Handoff.cfg -inv NoLostReport

check: model controls
