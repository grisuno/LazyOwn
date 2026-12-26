"""Calibrated trust gate for local-model routing, codegen and token policy.

The offline gate in :mod:`modules.model_gate` already fits Platt scaling and
evaluates ECE/Brier on decision records. This module makes that gate live:
it joins resolved call telemetry from :mod:`modules.loop.model_feedback`,
persists a trust report, filters demonstrably low-success pool members when
enforcement is enabled, lets calibration replace the static codegen model-size
floor, and annotates token-budget verdicts. Default mode is observe: nothing
is filtered until the operator enables ``loop_intel.model_trust.enforce``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from modules.loop import paths
from modules.model_gate import (
    DEFAULT_MAX_BRIER,
    DEFAULT_MAX_ECE,
    DEFAULT_MIN_SAMPLES,
    apply_platt,
    calibration_report,
    evaluate_gate,
    fit_platt,
)

TRUST_FILE = "model_trust.json"
DEFAULT_MIN_MEMBER_CALLS = 5
DEFAULT_MIN_MEMBER_SUCCESS = 0.25


def _config() -> dict[str, Any]:
    """Return merged model-trust settings with observe defaults."""
    defaults = {
        "enabled": True,
        "enforce": False,
        "min_samples": DEFAULT_MIN_SAMPLES,
        "max_ece": DEFAULT_MAX_ECE,
        "max_brier": DEFAULT_MAX_BRIER,
        "min_member_calls": DEFAULT_MIN_MEMBER_CALLS,
        "min_member_success": DEFAULT_MIN_MEMBER_SUCCESS,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("model_trust") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    defaults["enforce"] = bool(defaults.get("enforce", False))
    for key in ("min_samples", "min_member_calls"):
        try:
            defaults[key] = max(1, int(defaults.get(key, 1) or 1))
        except (TypeError, ValueError):
            defaults[key] = DEFAULT_MIN_SAMPLES if key == "min_samples" else DEFAULT_MIN_MEMBER_CALLS
    for key, fallback in (("max_ece", DEFAULT_MAX_ECE), ("max_brier", DEFAULT_MAX_BRIER), ("min_member_success", DEFAULT_MIN_MEMBER_SUCCESS)):
        try:
            defaults[key] = max(0.0, min(1.0, float(defaults.get(key, fallback) or fallback)))
        except (TypeError, ValueError):
            defaults[key] = fallback
    return defaults


def trust_path() -> Path:
    """Return the persisted model-trust report path."""
    return paths.store_path(TRUST_FILE)


def _member_stats(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Aggregate resolved success and mean confidence per member."""
    stats: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not row.get("resolved"):
            continue
        name = str(row.get("member", "") or "unknown")
        entry = stats.setdefault(name, {"calls": 0, "successes": 0, "confidence_sum": 0.0})
        entry["calls"] += 1
        entry["successes"] += 1 if row.get("success") else 0
        entry["confidence_sum"] += float(row.get("confidence", 0.0) or 0.0)
    for entry in stats.values():
        calls = max(1, int(entry["calls"]))
        entry["success_rate"] = round(entry["successes"] / calls, 4)
        entry["mean_confidence"] = round(entry["confidence_sum"] / calls, 4)
    return stats


def build_report(
    rows: Iterable[Mapping[str, Any]] | None = None,
    *,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a calibration + member-trust report from feedback rows.

    Args:
        rows: Optional raw model-feedback rows.
        config: Optional resolved config override.

    Returns:
        JSON-ready trust report.
    """
    from modules.loop import model_feedback

    settings = dict(config or _config())
    raw_rows = [dict(row) for row in rows] if rows is not None else model_feedback.read_rows()
    resolved = model_feedback.resolved_calls(raw_rows)
    decisions = model_feedback.decision_records(raw_rows)
    calibration = calibration_report(decisions).to_dict()
    gate = evaluate_gate(
        calibration_report(decisions),
        min_samples=int(settings.get("min_samples", DEFAULT_MIN_SAMPLES)),
        max_ece=float(settings.get("max_ece", DEFAULT_MAX_ECE)),
        max_brier=float(settings.get("max_brier", DEFAULT_MAX_BRIER)),
    )
    platt = fit_platt(decisions) if decisions else None
    members = _member_stats(resolved)
    blocked: list[str] = []
    for name, entry in members.items():
        if int(entry.get("calls", 0)) >= int(settings.get("min_member_calls", DEFAULT_MIN_MEMBER_CALLS)) and float(
            entry.get("success_rate", 0.0)
        ) < float(settings.get("min_member_success", DEFAULT_MIN_MEMBER_SUCCESS)):
            blocked.append(name)
    calibrated = int(decisions and len(decisions) or 0) >= int(settings.get("min_samples", DEFAULT_MIN_SAMPLES))
    return {
        "schema": "lazyown.model-trust/v1",
        "generated_at": time.time(),
        "enabled": bool(settings.get("enabled", True)),
        "enforce": bool(settings.get("enforce", False)),
        "config": settings,
        "samples": len(decisions),
        "calibrated": calibrated,
        "gate": gate,
        "platt": platt,
        "members": members,
        "blocked_members": sorted(blocked),
    }


def refresh(force: bool = False, max_age_sec: float = 60.0) -> dict[str, Any]:
    """Build and persist a trust report, reusing a fresh report unless forced.

    Args:
        force: Recompute even when the cached report is fresh.
        max_age_sec: Cache lifetime in seconds.

    Returns:
        The trust report mapping.
    """
    target = trust_path()
    if not force:
        try:
            if target.is_file():
                cached = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and (time.time() - float(cached.get("generated_at", 0.0) or 0.0)) < max_age_sec:
                    return cached
        except Exception:
            pass
    report = build_report()
    try:
        target.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
        paths.restrict_file(target)
    except Exception:
        pass
    return report


def load_report() -> dict[str, Any]:
    """Load the cached report or return an empty mapping."""
    try:
        target = trust_path()
        if not target.is_file():
            return {}
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def calibrated_confidence(confidence: float, report: Mapping[str, Any] | None = None) -> float:
    """Apply the persisted Platt map when calibration data exists."""
    data = dict(report or load_report())
    platt = data.get("platt")
    if isinstance(platt, Mapping) and int(platt.get("samples", 0) or 0) > 0:
        return apply_platt(confidence, platt)
    return min(1.0, max(0.0, float(confidence or 0.0)))


def member_allowed(name: str, *, report: Mapping[str, Any] | None = None) -> bool:
    """Return whether a pool member may be used under current trust policy.

    Enforcement is opt-in: in observe mode every member is allowed.

    Args:
        name: Pool member name.
        report: Optional trust report.

    Returns:
        False only when enforcement is on and the member is blocked.
    """
    config = _config()
    if not config.get("enabled", True) or not config.get("enforce", False):
        return True
    data = dict(report or load_report()) or refresh()
    if not data.get("enforce", False):
        return True
    return str(name) not in set(data.get("blocked_members") or [])


def filter_members(chain: list[dict[str, Any]], *, report: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Filter blocked members when enforcement is enabled.

    The filter fails open when it would remove every leg so a misconfigured
    gate cannot strand the autonomous loop.

    Args:
        chain: Ordered pool member mappings.
        report: Optional trust report.

    Returns:
        The allowed members, or the original chain when all would be blocked.
    """
    if not chain:
        return chain
    data = dict(report or load_report())
    config = _config()
    if not config.get("enforce", False) or not data.get("enforce", False):
        return chain
    def _is_llamacpp(member: Mapping[str, Any]) -> bool:
        return str(member.get("model", "") or "").partition(":")[0].strip().lower() == "llamacpp"

    allowed = [
        member
        for member in chain
        if _is_llamacpp(member) or member_allowed(str(member.get("name", "")), report=data)
    ]
    return allowed or chain


def calibrated_codegen_allowed(members: Iterable[Mapping[str, Any]]) -> bool | None:
    """Return calibration-based codegen eligibility, or None when uncalibrated.

    Args:
        members: Codegen candidate pool members.

    Returns:
        True when the gate passes and at least one member is trusted,
        False when calibrated but every candidate is blocked, or None when
        there is not enough calibration evidence to replace the size floor.
    """
    report = refresh()
    if not report.get("calibrated"):
        return None
    if not bool((report.get("gate") or {}).get("ok")):
        return False
    allowed = {name for name in (report.get("members") or {}) if name not in set(report.get("blocked_members") or [])}
    names = [str(member.get("name", "")) for member in members if isinstance(member, Mapping)]
    if not allowed:
        return None
    return any(name in allowed for name in names) if names else True


def guarded_token_verdict(policy: Any, ledger: Any, task_id: str, intent_id: int = 0) -> dict[str, Any]:
    """Run the token-policy guard and annotate the verdict with trust state.

    Args:
        policy: Termination policy exposing ``guard(task_id, ledger, intent_id=...)``.
        ledger: Token ledger used by the loop.
        task_id: Loop task id.
        intent_id: Optional intent id for per-intent limits.

    Returns:
        Verdict mapping adjusted by :func:`adjust_token_verdict`.
    """
    return adjust_token_verdict(policy.guard(task_id, ledger, intent_id=intent_id))


def adjust_token_verdict(verdict: Mapping[str, Any]) -> dict[str, Any]:
    """Annotate a token-budget verdict with the current trust state.

    Under enforcement, an uncalibrated or failing gate degrades the action
    to ``deterministic_only`` for tasks that still have budget, keeping
    expensive LLM calls behind the measured trust boundary.

    Args:
        verdict: Token policy verdict mapping.

    Returns:
        New verdict mapping (never mutates the input).
    """
    out = dict(verdict or {})
    config = _config()
    if not config.get("enabled", True):
        return out
    report = refresh()
    out["model_trust"] = {
        "enforce": bool(config.get("enforce", False)),
        "calibrated": bool(report.get("calibrated", False)),
        "gate_ok": bool((report.get("gate") or {}).get("ok", False)),
        "samples": int(report.get("samples", 0) or 0),
        "blocked_members": list(report.get("blocked_members") or []),
    }
    if config.get("enforce", False) and not bool((report.get("gate") or {}).get("ok", False)):
        if str(out.get("action", "continue")) == "continue":
            out["action"] = "deterministic_only"
            out["reason"] = str(out.get("reason", "") or "model trust gate uncalibrated")
    return out


__all__ = [
    "DEFAULT_MIN_MEMBER_CALLS",
    "DEFAULT_MIN_MEMBER_SUCCESS",
    "TRUST_FILE",
    "adjust_token_verdict",
    "build_report",
    "calibrated_codegen_allowed",
    "calibrated_confidence",
    "filter_members",
    "guarded_token_verdict",
    "load_report",
    "member_allowed",
    "refresh",
    "trust_path",
]
