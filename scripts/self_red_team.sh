#!/usr/bin/env bash
# Self-red-team: run the crown-jewel regression suites plus the honesty
# lint and a mutation smoke. Used by the weekly scheduled workflow so an
# external auditor is never the first to notice a regression.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

FAILED=0

run() {
    echo
    echo "== $*"
    if ! "$@"; then
        echo "FAILED: $*"
        FAILED=1
    fi
}

run python scripts/check_claims.py README.md COMPARISON.md --matrix docs/capability-matrix.md

run python -m pytest \
    tests/test_capability_honesty.py \
    tests/test_security_hardening_v3.py \
    tests/test_security_hardening_v4.py \
    tests/test_security_hardening_v5.py \
    tests/test_beacon_first_checkin.py \
    tests/test_loop_hardening_quickwins.py \
    tests/test_loop_stage_summary.py \
    tests/test_chain_authorize.py \
    tests/test_chain_state_bounds.py \
    tests/test_auto_pwn_authorize.py \
    tests/test_auto_pwn_resume.py \
    tests/test_beacon_loop_authorize.py \
    tests/test_beacon_loop_evidence.py \
    tests/test_exploit_engine_target_io.py \
    tests/test_detection_map.py \
    tests/test_stage_inprocess.py \
    -q

run python scripts/mutation_gate.py tests/run_mutation_beacon_dispatch.py
run python scripts/mutation_gate.py tests/run_mutation_outcome_bus.py
run python scripts/mutation_gate.py tests/run_mutation_autonomous_ops.py

if [ "$FAILED" -ne 0 ]; then
    echo
    echo "self-red-team: FAILED"
    exit 1
fi
echo
echo "self-red-team: OK"
