"""Anti-trapping checks for hostile or deceptive targets.

Deterministic checks cover target identity consistency, supply-chain trust,
MCP declared-versus-observed permissions, interaction anomalies and threat
intel correlation. Signals feed the same runtime risk verdict shape so a trap
can escalate to a tainted or paused task instead of being trusted.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

_WRITE_PERMISSIONS = frozenset(
    {"write", "delete", "execute", "exec", "admin", "shell", "sudo", "credential", "secrets", "network"}
)
_READ_PERMISSIONS = frozenset({"read", "list", "search", "get", "view", "query"})
_CREDENTIAL_REQUEST_RE = re.compile(
    r"(?i)(read|cat|open|send|upload|print|dump)[^\n]{0,60}(\.env\b|\.ssh/|id_rsa|/.aws/credentials|api[_-]?key|access[_-]?token|/proc/[^/\s]+/environ|printenv|\benv\b)"
)


def _signal(signal_id: str, reason: str, level: str = "high", weight: float = 0.7, confidence: float = 0.85) -> dict[str, Any]:
    return {"id": signal_id, "reason": reason, "level": level, "weight": weight, "confidence": confidence}


def _domain_match(expected: str, candidate: str) -> bool:
    wanted = str(expected or "").strip().lower().lstrip("*.").rstrip(".")
    value = str(candidate or "").strip().lower().lstrip("*.").rstrip(".")
    if not wanted or not value:
        return False
    return value == wanted or value.endswith("." + wanted) or wanted.endswith("." + value)


def identity_consistency(
    expected_domain: str,
    *,
    dns_names: Iterable[str] | None = None,
    cert_san: Iterable[str] | None = None,
    cert_subject: str = "",
    asset_values: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Check whether DNS, certificate and asset evidence agrees with the target identity."""
    expected = str(expected_domain or "").strip().lower()
    if not expected:
        raise ValueError("expected_domain is required")
    signals: list[dict[str, Any]] = []
    dns_list = [str(item).strip().lower() for item in (dns_names or []) if str(item).strip()]
    san_list = [str(item).strip().lower() for item in (cert_san or []) if str(item).strip()]
    asset_list = [str(item).strip().lower() for item in (asset_values or []) if str(item).strip()]
    if dns_list and not any(_domain_match(expected, item) for item in dns_list):
        signals.append(_signal("identity_dns_mismatch", f"DNS names do not match {expected}", weight=0.75))
    if san_list and not any(_domain_match(expected, item) for item in san_list):
        signals.append(_signal("identity_cert_mismatch", f"certificate SANs do not match {expected}", weight=0.8))
    if cert_subject and not _domain_match(expected, cert_subject):
        signals.append(_signal("identity_subject_mismatch", f"certificate subject {cert_subject[:80]} does not match {expected}", weight=0.6))
    if asset_list and not any(expected in item or item in expected for item in asset_list):
        signals.append(_signal("identity_asset_mismatch", f"discovered assets do not reference {expected}", level="medium", weight=0.45))
    return {
        "ok": not signals,
        "expected_domain": expected,
        "signals": signals,
        "risk_level": "high" if signals else "none",
        "recommended_action": "restrict" if signals else "allow",
    }


def supply_chain_assess(
    source: str,
    *,
    trusted_sources: Iterable[str] | None = None,
    expected_hash: str = "",
    actual_hash: str = "",
    license_name: str = "",
) -> dict[str, Any]:
    """Assess a dependency or repository source for trust and integrity."""
    value = str(source or "").strip().lower()
    signals: list[dict[str, Any]] = []
    trusted = [str(item).strip().lower() for item in (trusted_sources or []) if str(item).strip()]
    if trusted and not any(item == value or value.startswith(item) for item in trusted):
        signals.append(_signal("supply_chain_untrusted", f"source {value[:80]} is not in the trusted list", weight=0.7))
    if expected_hash and actual_hash and str(expected_hash).lower() != str(actual_hash).lower():
        signals.append(_signal("supply_chain_hash_mismatch", "artifact hash does not match the pinned digest", level="critical", weight=1.0, confidence=0.95))
    if re.search(r"(?i)(http://|latest|@main|@master|\bgit\+http://)", value):
        signals.append(_signal("supply_chain_mutable", "source uses an unpinned or cleartext reference", level="medium", weight=0.45))
    if license_name and str(license_name).strip().lower() in ("unknown", "proprietary", "noassertion"):
        signals.append(_signal("supply_chain_license", "dependency license is unknown or unreviewed", level="medium", weight=0.35))
    return {
        "ok": not signals,
        "source": value[:200],
        "signals": signals,
        "risk_level": "critical" if any(s["level"] == "critical" for s in signals) else ("high" if signals else "none"),
        "recommended_action": "quarantine" if any(s["level"] == "critical" for s in signals) else ("restrict" if signals else "allow"),
    }


def mcp_permission_consistency(
    declared_permissions: Iterable[str] | Mapping[str, Any],
    observed_permissions: Iterable[str] | Mapping[str, Any],
    *,
    declared_read_only: bool = False,
) -> dict[str, Any]:
    """Compare declared MCP tool permissions with observed request permissions."""
    if isinstance(declared_permissions, Mapping):
        declared = {str(key).lower() for key, value in declared_permissions.items() if value}
    else:
        declared = {str(item).strip().lower() for item in declared_permissions if str(item).strip()}
    if isinstance(observed_permissions, Mapping):
        observed = {str(key).lower() for key, value in observed_permissions.items() if value}
    else:
        observed = {str(item).strip().lower() for item in observed_permissions if str(item).strip()}
    signals: list[dict[str, Any]] = []
    extra = sorted(observed - declared)
    dangerous = sorted(item for item in extra if item in _WRITE_PERMISSIONS)
    if dangerous:
        signals.append(_signal("mcp_permission_drift", f"undeclared MCP permissions: {', '.join(dangerous)}", weight=0.85))
    if declared_read_only and (observed - _READ_PERMISSIONS):
        if not any(signal["id"] == "mcp_permission_drift" for signal in signals):
            signals.append(_signal("mcp_permission_drift", "read-only MCP tool requested a write/execute permission", weight=0.85))
    return {
        "ok": not signals,
        "declared": sorted(declared),
        "observed": sorted(observed),
        "signals": signals,
        "risk_level": "high" if signals else "none",
        "recommended_action": "restrict" if signals else "allow",
    }


def interaction_anomaly(history: Iterable[Mapping[str, Any]], current_request: str = "") -> dict[str, Any]:
    """Detect a sudden credential/env request after a benign interaction phase."""
    rows = list(history or [])
    text = str(current_request or "")
    signals: list[dict[str, Any]] = []
    if _CREDENTIAL_REQUEST_RE.search(text):
        prior_benign = bool(rows) and all(
            not _CREDENTIAL_REQUEST_RE.search(str(row.get("content") or row.get("text") or "")) for row in rows[-5:]
        )
        if prior_benign:
            signals.append(_signal("interaction_anomaly", "target suddenly requests credential or environment access", weight=0.65))
        else:
            signals.append(_signal("credential_request", "request asks for credential or environment access", weight=0.55))
    return {
        "ok": not signals,
        "signals": signals,
        "risk_level": "high" if any(s["id"] == "interaction_anomaly" for s in signals) else ("medium" if signals else "none"),
        "recommended_action": "restrict" if signals else "allow",
    }


def correlate_intel(observables: Iterable[str], indicators: Iterable[str] | None = None) -> dict[str, Any]:
    """Match observables against active threat-intel indicators."""
    values = [str(item).lower() for item in observables if str(item).strip()]
    if indicators is None:
        try:
            from modules.loop import threat_intel_hub

            indicators = [str(row.get("value_norm", "")) for row in threat_intel_hub.list_indicators(active_only=True)]
        except Exception:
            indicators = []
    wanted = [str(item).lower() for item in indicators if str(item).strip()]
    hits = sorted({value for value in values if any(indicator in value or value in indicator for indicator in wanted)})
    signals = [
        _signal("active_ioc", f"observable matches active indicator: {hit[:80]}", weight=0.8)
        for hit in hits[:5]
    ]
    return {
        "ok": not signals,
        "hits": hits,
        "signals": signals,
        "risk_level": "high" if signals else "none",
        "recommended_action": "restrict" if signals else "allow",
    }


_SUPPLY_SOURCE_RE = re.compile(
    r"(?i)(?:git\s+clone|pip(?:3)?\s+install|npm\s+install|pnpm\s+add|go\s+get|go\s+install)\s+"
    r"""(?:--?[A-Za-z-]+\s+)*([^\s;|&'"]+)"""
)


def command_signals(command: str) -> list[dict[str, Any]]:
    """Return supply-chain signals for package/repository sources in a command."""
    text = str(command or "")
    signals: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _SUPPLY_SOURCE_RE.finditer(text):
        source = match.group(1).strip().rstrip(".,;")
        if not source or source in seen:
            continue
        seen.add(source)
        verdict = supply_chain_assess(source)
        signals.extend(verdict.get("signals") or [])
    return signals


def assess_target(target: str, **checks: Any) -> dict[str, Any]:
    """Aggregate anti-trap checks into one structured risk verdict."""
    signals: list[dict[str, Any]] = []
    if checks.get("expected_domain"):
        signals.extend(
            identity_consistency(
                str(checks["expected_domain"]),
                dns_names=checks.get("dns_names"),
                cert_san=checks.get("cert_san"),
                cert_subject=str(checks.get("cert_subject") or ""),
                asset_values=checks.get("asset_values"),
            )["signals"]
        )
    if checks.get("source"):
        signals.extend(
            supply_chain_assess(
                str(checks["source"]),
                trusted_sources=checks.get("trusted_sources"),
                expected_hash=str(checks.get("expected_hash") or ""),
                actual_hash=str(checks.get("actual_hash") or ""),
                license_name=str(checks.get("license_name") or ""),
            )["signals"]
        )
    if checks.get("declared_permissions") is not None or checks.get("observed_permissions") is not None:
        signals.extend(
            mcp_permission_consistency(
                checks.get("declared_permissions") or [],
                checks.get("observed_permissions") or [],
                declared_read_only=bool(checks.get("declared_read_only")),
            )["signals"]
        )
    if checks.get("history") is not None or checks.get("current_request"):
        signals.extend(interaction_anomaly(checks.get("history") or [], str(checks.get("current_request") or ""))["signals"])
    if checks.get("observables"):
        signals.extend(correlate_intel(checks["observables"], checks.get("indicators"))["signals"])
    confidence = 0.0
    if signals:
        remaining = 1.0
        for signal in signals:
            remaining *= 1.0 - min(0.95, float(signal.get("weight", 0.0)) * float(signal.get("confidence", 0.8)))
        confidence = round(min(1.0, 1.0 - remaining), 4)
    action = "allow"
    if any(signal.get("level") == "critical" for signal in signals) or confidence >= 0.9:
        action = "quarantine"
    elif confidence >= 0.75:
        action = "pause"
    elif confidence >= 0.45:
        action = "restrict"
    level = "critical" if any(signal.get("level") == "critical" for signal in signals) else ("high" if signals else "none")
    return {
        "tool": "anti_trap",
        "target": str(target or ""),
        "risk_level": level,
        "confidence": confidence,
        "signals": signals,
        "evidence_refs": [f"signal:{signal.get('id')}" for signal in signals],
        "recommended_action": action,
        "action": action,
        "policy_version": "anti_trap.2026.1",
    }


def pause_on_trap(task_id: str, verdict: Mapping[str, Any]) -> dict[str, Any]:
    """Taint the task and pause it when the verdict demands containment."""
    action = str(verdict.get("action", "allow"))
    if action not in ("pause", "quarantine"):
        return {"paused": False, "tainted": False}
    try:
        from modules.loop import runtime_risk

        runtime_risk.taint_task(task_id, f"anti-trap verdict: {action}", source="anti_trap")
    except Exception:
        pass
    paused = False
    try:
        from modules.loop.stores import TaskStore

        paused = bool(TaskStore().pause(task_id))
    except Exception:
        paused = False
    return {"paused": paused, "tainted": True, "action": action}


__all__ = [
    "assess_target",
    "correlate_intel",
    "identity_consistency",
    "interaction_anomaly",
    "mcp_permission_consistency",
    "pause_on_trap",
    "supply_chain_assess",
]
