#!/usr/bin/env bash
# Model-check every TLA+ spec in this directory with TLC.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f tla2tools.jar ]; then
    echo "[*] downloading tla2tools.jar"
    curl -sL --max-time 120 -o tla2tools.jar \
        https://github.com/tlaplus/tlaplus/releases/latest/download/tla2tools.jar
fi
check() {
    local module="$1" config="$2"
    echo "=== ${module} (${config}) ==="
    java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config "${config}" "${module}.tla" 2>&1 \
        | grep -E "Error|violated|No error" | head -2 || true
}
check MC BeaconLifecycle.cfg
check MCAcked BeaconLifecycleAcked.cfg
check MCAcked BeaconLifecycleAckedNoDedupe.cfg
check MCLoop LoopLifecycle.cfg
check MCApproval ChainApproval.cfg
check MCTokenBudget TokenBudget.cfg
# Witness configs: these are expected to report a violation.
check MCLoop LoopLifecycleNoLease.cfg
check MCApproval ChainApprovalOpen.cfg
check MCApproval ChainApprovalLate.cfg
check MCTokenBudget TokenBudgetOvershoot.cfg
rm -f MC_TTrace_*.tla MCAcked_TTrace_*.tla MCLoop_TTrace_*.tla MCApproval_TTrace_*.tla MCTokenBudget_TTrace_*.tla
rm -rf states
