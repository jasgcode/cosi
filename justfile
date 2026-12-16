set positional-arguments

check: lint types boundaries rust (test "--hypothesis-profile=ci") model controls

format:
    ruff check --select I --fix src tests
    ruff format src tests
    cargo fmt --all

lint:
    ruff format --check src tests
    ruff check src tests

types:
    ty check --error-on-warning src tests

boundaries:
    tach check --exact

rust:
    cargo fmt --all -- --check
    cargo clippy --locked --workspace --all-targets -- -D warnings
    cargo test --locked --workspace

execution:
    python -m pytest -q tests/contracts -v

realtime:
    python -m pytest -v tests/realtime

replay path:
    python -m cosi.supervisor.replay "$1"

rescore directory:
    python -m cosi_experiments.episode "$1"

storage *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.storage_stress "$@"

durable *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.durable "$@"

stress *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.stress "$@"

stream *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.stream_stress "$@"

async-ipc *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.async_stress "$@"

controller *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.controller_stress "$@"

watchdog *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.watchdog_stress "$@"

full-matrix *args:
    COSI_FULL_MATRIX=1 python -m pytest -q "$@"

test *args:
    python -m pytest -q "$@"

verify-tlx:
    @echo "9d8ee5f36185d9e112a02c1ca28a94f58c62586e138d5c7121aa5736d3fbe2d5  $(command -v tlx)" | sha256sum --check --status - || { echo 'Expected TLX v0.3.0 for Linux x86-64. See README.md.' >&2; exit 1; }

model: verify-tlx
    tlx check spec/Handoff.tla -config spec/Handoff.cfg -workers 1 -interp

controls: verify-tlx
    #!/usr/bin/env bash
    set -euo pipefail
    expect_violation() {
        local invariant="$1" result status=0
        shift
        result=$(tlx check spec/Handoff.tla -workers 1 -interp "$@" 2>&1) || status=$?
        if [[ "$status" != 12 || "$result" != *"Invariant $invariant is violated."* ]]; then
            printf 'Expected TLX exit 12 for %s, got %s\n' "$invariant" "$status" >&2
            printf '%s\n' "$result" >&2
            exit 1
        fi
        printf 'Found expected counterexample to %s\n' "$invariant"
    }
    expect_violation NoOldWorkAfterGrant -config spec/HandoffBroken.cfg
    expect_violation NoSuccessfulHandoff -config spec/Handoff.cfg -inv NoSuccessfulHandoff
    expect_violation NoLostReport -config spec/Handoff.cfg -inv NoLostReport
    expect_violation NoStartInRevocationGap -config spec/Handoff.cfg -inv NoStartInRevocationGap
    expect_violation NoGrantAfterStaleRefusal -config spec/Handoff.cfg -inv NoGrantAfterStaleRefusal
    expect_violation NoExpiryDuringTransfer -config spec/Handoff.cfg -inv NoExpiryDuringTransfer

profile:
    @test "${PIXI_ENVIRONMENT_NAME:-}" = profile || { echo 'Run pixi run --locked -e profile just profile' >&2; exit 1; }
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_experiments.profile_replay

camera *args:
    cargo build --locked --quiet --release -p cosi-camera
    python -m cosi_experiments.camera_stress "$@"

camera-profile:
    @test "${PIXI_ENVIRONMENT_NAME:-}" = profile || { echo 'Run pixi run --locked -e profile just camera-profile' >&2; exit 1; }
    cargo build --locked --quiet --release -p cosi-camera
    python -m cosi_experiments.camera_profile
