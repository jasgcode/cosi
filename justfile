set positional-arguments

check: lint types boundaries rust (test "--hypothesis-profile=ci") model controls

quick:
    python -m pytest -q tests/kernel tests/test_model_configs.py tests/test_package.py \
        tests/contracts/test_execution.py tests/contracts/test_bounds.py \
        tests/contracts/test_controller.py tests/contracts/test_policy.py \
        tests/contracts/test_replay.py tests/contracts/test_experiment.py::test_plan

format:
    ruff check --select I --fix src performance packs tests
    ruff format src performance packs tests
    cargo fmt --all

lint:
    ruff format --check src performance packs tests
    ruff check src performance packs tests

types:
    ty check --error-on-warning src performance packs tests

boundaries:
    tach check --exact
    tach check-external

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
    python src/cosi/experiments/episode.py "$1"

storage *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.storage_stress "$@"

durable *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.durable "$@"

stress *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.stress "$@"

stream *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.stream_stress "$@"

async-ipc *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.async_stress "$@"

controller *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.controller_stress "$@"

watchdog *args:
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.watchdog_stress "$@"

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

_docs-deps:
    @test -x docs/site/node_modules/.bin/astro && test docs/site/node_modules/.package-lock.json -nt docs/site/package-lock.json || pixi exec -s nodejs=24 -- npm --prefix docs/site ci --no-audit --no-fund

docs-build: _docs-deps
    pixi exec -s nodejs=24 -- npm --prefix docs/site run build
    test -s docs/site/dist/index.html

docs-examples:
    python -m pytest -q docs/check_examples.py

docs-check: docs-examples docs-build

docs: docs-build
    pixi exec -s nodejs=24 -- npm --prefix docs/site run preview -- --host 127.0.0.1 --port 8793

docs-dev: _docs-deps
    pixi exec -s nodejs=24 -- npm --prefix docs/site run dev -- --host 127.0.0.1

profile:
    @test "${PIXI_ENVIRONMENT_NAME:-}" = profile || { echo 'Run pixi run --locked -e profile just profile' >&2; exit 1; }
    cargo build --locked --quiet --release -p cosi-executor
    python -m cosi_perf.profile_replay

camera *args:
    cargo build --locked --quiet --release -p cosi-camera
    python -m cosi_perf.camera_stress "$@"

camera-profile:
    @test "${PIXI_ENVIRONMENT_NAME:-}" = profile || { echo 'Run pixi run --locked -e profile just camera-profile' >&2; exit 1; }
    cargo build --locked --quiet --release -p cosi-camera
    python -m cosi_perf.camera_profile
