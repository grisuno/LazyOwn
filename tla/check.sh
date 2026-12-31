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
check MCLeaseFencing LeaseFencing.cfg
check MCPlanLedger BeaconPlanLedger.cfg
check MCBeaconProtocol BeaconProtocol.cfg
check MCBlackObsidianC2 BlackObsidianC2.cfg
check MCBeaconMutation BeaconMutation.cfg
check MCPolicyResolution PolicyResolution.cfg
# Witness configs: these are expected to report a violation.
check MCLoop LoopLifecycleNoLease.cfg
check MCLoop LoopLifecycleNoFrontierGate.cfg
check MCApproval ChainApprovalOpen.cfg
check MCApproval ChainApprovalLate.cfg
check MCTokenBudget TokenBudgetOvershoot.cfg
check MCLeaseFencing LeaseFencingNoFence.cfg
check MCPlanLedger BeaconPlanLedgerNoDedupe.cfg
check MCBeaconProtocol BeaconProtocolNoReplayCheck.cfg
check MCBlackObsidianC2 BlackObsidianC2NoBinding.cfg
check MCBlackObsidianC2 BlackObsidianC2LegacyDowngrade.cfg
check MCBlackObsidianC2 BlackObsidianC2NoReplay.cfg
check MCBeaconMutation BeaconMutationLeaky.cfg
check MCPolicyResolution PolicyResolutionNoShadow.cfg
check MCPolicyResolution PolicyResolutionNoGuardError.cfg
check MCPolicyResolution PolicyResolutionNoConstruction.cfg
check MCPolicyResolution PolicyResolutionNoCatalogue.cfg
rm -f MC*_TTrace_*.tla MC*_TTrace_*.bin
rm -rf states
