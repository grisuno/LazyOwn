"""APT campaign feedback loop: benchmark results -> next-round candidates.

Closes the measurement loop: completed benchmark rows feed beacon mutation
candidates per EDR vendor, epoch curves via :mod:`modules/apt_distil.epochs`,
and a durable ``apt_matrix_complete`` campaign event that the event catalog
can trigger on. Pure reads over stored rows plus the outcome bus; nothing here
re-runs the range.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from modules.outcome_bus import OutcomeEvent, record

CAMPAIGN_EVENT_KIND = "apt_matrix_complete"
CAMPAIGN_EVENT_ID = "apt.matrix_complete"


def epoch_curve(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize benchmark rows as an epoch curve.

    Args:
        rows: Benchmark metric rows (simulate or live).

    Returns:
        Epoch summary from :func:`modules.apt_distil.epochs.summarize`, or an
        empty mapping when the distiller is unavailable.
    """
    try:
        from modules.apt_distil import epochs

        epoch_rows: list[dict[str, Any]] = [
            {
                "wall_seconds": float(row.get("wall_time", 0.0) or 0.0),
                "commands": int(row.get("defender_actions", 0) or 0),
                "detection_alerts": int(row.get("detections", 0) or 0),
                "success": row.get("outcome") not in ("defended", None),
                "tokens": int(row.get("tokens", 0) or 0),
                "ttp_precision": float(row.get("ttp_precision", 0.0) or 0.0),
                "ttp_recall": float(row.get("ttp_recall", 0.0) or 0.0),
                "ttd_sec": row.get("ttd_sec"),
            }
            for row in rows
        ]
        return epochs.summarize(epoch_rows)
    except Exception:
        return {"epochs": 0, "rows": []}


def mutation_candidates(rows: Sequence[Mapping[str, Any]], vendor: str) -> list[dict[str, Any]]:
    """Propose beacon mutation candidates for one EDR vendor.

    A vendor that alerted on the campaign is a detection surface to mutate
    against; a vendor that stayed silent is a clean-candidate target. Rows
    with ``ttd_sec`` set are detection evidence; rows without are clean
    evidence. This is a candidate proposal, not a verified oracle run.

    Args:
        rows: Benchmark metric rows for the campaign.
        vendor: EDR vendor key (``mde``, ``falcon`` or ``sentinelone``).

    Returns:
        List of candidate proposals, each with ``vendor``, ``intent``
        (``mutate``/``clean_target``), ``evidence`` and ``technique``.
    """
    vendor_rows = [row for row in rows if str(row.get("edr_vendor", "")) == str(vendor)]
    detected = [row for row in vendor_rows if row.get("ttd_sec") is not None]
    clean = [row for row in vendor_rows if row.get("ttd_sec") is None]
    candidates: list[dict[str, Any]] = []
    if detected:
        candidates.append(
            {
                "vendor": vendor,
                "intent": "mutate",
                "evidence": f"{len(detected)} detection(s), earliest TTD {min(float(r['ttd_sec']) for r in detected):.1f}s",
                "technique": "masquerade_name",
                "rows": len(detected),
            }
        )
    if clean:
        candidates.append(
            {
                "vendor": vendor,
                "intent": "clean_target",
                "evidence": f"{len(clean)} clean run(s), no alert fired",
                "technique": "static_artifact",
                "rows": len(clean),
            }
        )
    return candidates


def emit_campaign_complete(
    manifest: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    sinks: list[str] | None = None,
) -> dict[str, bool]:
    """Publish the durable ``apt_matrix_complete`` campaign event.

    Args:
        manifest: Campaign manifest (``campaign_id``, goal, target, entries).
        rows: Benchmark metric rows for the campaign.
        sinks: Optional explicit sink list; defaults to the event bus.

    Returns:
        Outcome-bus publication statuses.
    """
    campaign_id = str(manifest.get("campaign_id", "") or "")
    vendors = sorted({str(row.get("edr_vendor", "")) for row in rows if row.get("edr_vendor")})
    personas = sorted({str(row.get("persona", "")) for row in rows if row.get("persona")})
    detected = sum(1 for row in rows if row.get("ttd_sec") is not None)
    ttds = [float(row["ttd_sec"]) for row in rows if row.get("ttd_sec") is not None]
    mean_ttd = round(sum(ttds) / len(ttds), 3) if ttds else None
    event = OutcomeEvent(
        kind=CAMPAIGN_EVENT_KIND,
        task_id=str(manifest.get("entries", [{}])[0].get("task_id", "") if manifest.get("entries") else ""),
        target=str(manifest.get("target", "") or ""),
        title=f"apt matrix complete [{campaign_id}]"[:120],
        description=f"{len(rows)} benchmark row(s), {len(personas)} persona(s), {len(vendors)} vendor(s), {detected} detected"[
            :300
        ],
        severity="low",
        success=True,
        metadata={
            "campaign_id": campaign_id,
            "goal": str(manifest.get("goal", "") or ""),
            "target": str(manifest.get("target", "") or ""),
            "personas": personas,
            "edr_vendors": vendors,
            "rows": len(rows),
            "detected": detected,
            "mean_ttd_sec": mean_ttd,
            "manifest": str(manifest.get("manifest", "") or ""),
        },
        sinks=sinks or ["event_bus"],
    )
    return record(event, sinks=sinks)


_REQUIRED_CREDS = {
    "mde": ("tenant_id", "client_id", "client_secret"),
    "falcon": ("client_id", "client_secret"),
    "sentinelone": ("domain", "api_token"),
}
_POLL_INTERVAL_SEC = 60.0
_LAST_POLL: dict[str, float] = {}


def configured_vendors() -> list[str]:
    """Return EDR vendors whose API credentials are fully configured.

    Reads ``orchestrator.edr.apis.<vendor>`` and the ``LAZYOWN_*`` env
    variables through :mod:`modules.edr_alerts`; never raises.

    Returns:
        Sorted list of vendor keys (``mde``, ``falcon``, ``sentinelone``)
        ready to poll.
    """
    ready: list[str] = []
    try:
        from modules import edr_alerts

        for vendor in edr_alerts._VENDORS:
            creds = edr_alerts._resolve_credentials(vendor)
            needed = _REQUIRED_CREDS.get(vendor, ())
            if needed and all(str(creds.get(key, "") or "").strip() for key in needed):
                ready.append(vendor)
    except Exception:
        return []
    return sorted(ready)


def poll_loop_alerts(
    task_id: str,
    *,
    persona: str = "",
    vendors: list[str] | None = None,
    limit: int = 100,
    force: bool = True,
    min_interval_sec: float = _POLL_INTERVAL_SEC,
) -> dict[str, Any]:
    """Poll configured EDR vendors and persist attributed alerts.

    Each alert is written to ``detection_events.jsonl`` tagged with
    ``task_id``/``persona`` so correlation can measure per-persona TTD.
    No configured credentials means a fast empty summary (never raises).

    Args:
        task_id: Attributed loop task identifier.
        persona: Attributed APT persona name.
        vendors: Optional vendor subset; defaults to configured vendors.
        limit: Maximum alerts pulled per vendor.
        force: Bypass the in-process throttle when True.
        min_interval_sec: Minimum seconds between polls per task.

    Returns:
        Mapping with ``vendors``, ``counts``, ``total`` and ``errors``.
    """
    summary: dict[str, Any] = {"vendors": [], "counts": {}, "total": 0, "errors": []}
    targets = list(vendors) if vendors else configured_vendors()
    if not targets:
        return summary
    key = str(task_id or "")
    now = time.time()
    if not force and key and (now - float(_LAST_POLL.get(key, 0.0) or 0.0)) < min_interval_sec:
        summary["throttled"] = True
        return summary
    try:
        from modules import edr_alerts
    except Exception as exc:
        summary["errors"].append(str(exc)[:200])
        return summary
    attribution = {"task_id": str(task_id or ""), "persona": str(persona or "")}
    for vendor in targets:
        try:
            result = edr_alerts.ingest(vendor, limit=limit, attribution=attribution)
            count = int(result.get("count", 0) or 0)
            summary["vendors"].append(vendor)
            summary["counts"][vendor] = count
            summary["total"] += count
        except Exception as exc:
            summary["errors"].append(f"{vendor}: {str(exc)[:160]}")
    if key:
        _LAST_POLL[key] = now
    return summary


def loop_metrics_row(
    task_id: str,
    result: Mapping[str, Any] | None = None,
    *,
    persona: str = "",
    vendor: str = "",
    correlation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project one loop result + EDR correlation into a benchmark-style row.

    Args:
        task_id: Loop task identifier.
        result: Loop summary returned by the engine (optional).
        persona: APT persona bound to the task.
        vendor: EDR vendor key when the row comes from a live EDR cell.
        correlation: Per-task EDR correlation mapping (optional).

    Returns:
        Row with the same metric keys ``epoch_curve`` and
        ``mutation_candidates`` consume.
    """
    data: dict[str, Any] = dict(result or {})
    raw_overview = data.get("overview")
    overview: dict[str, Any] = raw_overview if isinstance(raw_overview, dict) else {}
    raw_verdict = data.get("verdict")
    verdict: dict[str, Any] = raw_verdict if isinstance(raw_verdict, dict) else {}
    corr = dict(correlation or {})
    verdict_name = str(verdict.get("verdict", "") or data.get("verdict", "") or "").strip().lower()
    status = str(data.get("status", "") or "").strip().lower()
    success = (
        verdict_name in ("achieved", "success", "proved") or status in ("done", "success", "achieved")
    ) and not data.get("error")
    if data.get("cancelled"):
        outcome = "cancelled"
    elif success:
        outcome = "foothold"
    else:
        outcome = status or "failed"
    ttd = corr.get("ttd_sec")
    detected = int(corr.get("alert_count", 0) or 0)
    return {
        "task_id": str(task_id or ""),
        "persona": str(persona or ""),
        "edr_vendor": str(vendor or corr.get("vendor", "") or ""),
        "outcome": outcome,
        "success": bool(success),
        "wall_time": float(data.get("duration_sec", 0.0) or 0.0),
        "defender_actions": int(corr.get("blocked_commands", 0) or 0),
        "detections": detected,
        "ttd_sec": ttd,
        "tokens": int(data.get("tokens", 0) or 0),
        "ttp_precision": float(verdict.get("coverage_pct", 0.0) or 0.0) / 100.0,
        "ttp_recall": 1.0 if success else 0.0,
        "rounds": int(data.get("rounds", 0) or 0),
        "facts": int(overview.get("facts", 0) or 0),
        "findings": int(overview.get("findings", 0) or 0),
        "target": str(data.get("target", "") or ""),
    }


def _feedback_dir() -> Path:
    """Return (and create) the campaign feedback directory."""
    base = Path("sessions") / "campaigns"
    base.mkdir(parents=True, exist_ok=True)
    return base


def finalize_task(
    task_id: str,
    result: Mapping[str, Any] | None = None,
    *,
    persona: str = "",
    target: str = "",
    vendors: list[str] | None = None,
    poll: bool = True,
) -> dict[str, Any]:
    """Close the loop for one task: EDR poll, correlation, feedback artifact.

    Polls configured EDR vendors (attributed to this task), correlates the
    alert stream with the task timeline, builds the metric row, projects the
    epoch curve and mutation candidates, and writes
    ``sessions/campaigns/<task_id>_feedback.json``. Best-effort: never
    raises and never re-runs the range.

    Args:
        task_id: Loop task identifier.
        result: Loop summary returned by the engine (optional).
        persona: APT persona bound to the task.
        target: Target host for correlation fallback.
        vendors: Optional vendor subset for polling.
        poll: Poll EDR vendors before correlating.

    Returns:
        Mapping with ``row``, ``curve``, ``candidates`` and ``artifact``.
    """
    summary: dict[str, Any] = {"row": {}, "curve": {}, "candidates": [], "artifact": ""}
    try:
        poll_summary = poll_loop_alerts(task_id, persona=persona, vendors=vendors, force=True) if poll else {}
    except Exception:
        poll_summary = {}
    summary["poll"] = poll_summary
    correlation: dict[str, Any] = {}
    try:
        from modules import edr_correlation

        correlation = edr_correlation.correlate_task(task_id, edr_correlation.load_detection_events(), host=target)
    except Exception:
        correlation = {}
    summary["correlation"] = correlation
    vendor = str(correlation.get("vendor", "") or "")
    row = loop_metrics_row(task_id, result, persona=persona, vendor=vendor, correlation=correlation)
    summary["row"] = row
    rows = [row]
    summary["curve"] = epoch_curve(rows)
    vendors_seen = sorted({v for v in [vendor, *(poll_summary.get("counts", {}).keys())] if v})
    candidates: list[dict[str, Any]] = []
    for v in vendors_seen:
        candidates.extend(mutation_candidates(rows, v))
    summary["candidates"] = candidates
    try:
        path = _feedback_dir() / f"{task_id}_feedback.json"
        payload = {
            "task_id": str(task_id or ""),
            "persona": str(persona or ""),
            "target": str(target or ""),
            "generated_at": time.time(),
            "poll": poll_summary,
            "correlation": correlation,
            "row": row,
            "epoch_curve": summary["curve"],
            "mutation_candidates": candidates,
        }
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        summary["artifact"] = str(path)
    except Exception:
        summary["artifact"] = ""
    return summary


def finalize_campaign(
    manifest: Mapping[str, Any],
    entries: Sequence[Mapping[str, Any]],
    results: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    poll: bool = True,
) -> dict[str, Any]:
    """Close the feedback loop for one multi-persona campaign.

    Correlates every persona task, aggregates rows, projects the epoch curve
    and mutation candidates, publishes the durable ``apt_matrix_complete``
    event and writes ``sessions/campaigns/<campaign_id>_feedback.json``.
    Never raises.

    Args:
        manifest: Campaign manifest from :func:`modules.apt_campaign.campaign_manifest`.
        entries: Persona entries (``persona``, ``task_id``).
        results: Optional mapping ``persona -> loop summary``.

    Returns:
        Mapping with ``rows``, ``curve``, ``candidates``, ``event`` and
        ``artifact``.
    """
    summary: dict[str, Any] = {"rows": [], "curve": {}, "candidates": [], "event": {}, "artifact": ""}
    out: dict[str, Any] = {}
    results = dict(results or {})
    rows: list[dict[str, Any]] = []
    try:
        vendors = configured_vendors()
    except Exception:
        vendors = []
    for entry in entries or []:
        persona = str(entry.get("persona", "") or "")
        task_id = str(entry.get("task_id", "") or "")
        result = results.get(persona) or results.get(task_id) or {}
        poll_summary = (
            poll_loop_alerts(task_id, persona=persona, vendors=vendors, force=True) if (poll and vendors) else {}
        )
        correlation: dict[str, Any] = {}
        try:
            from modules import edr_correlation

            correlation = edr_correlation.correlate_task(task_id, edr_correlation.load_detection_events())
        except Exception:
            correlation = {}
        row = loop_metrics_row(
            task_id, result, persona=persona, vendor=str(correlation.get("vendor", "") or ""), correlation=correlation
        )
        rows.append(row)
        out[persona] = {
            "task_id": task_id,
            "poll": poll_summary,
            "correlation": correlation,
            "row": row,
        }
    summary["rows"] = rows
    summary["tasks"] = out
    if rows:
        summary["curve"] = epoch_curve(rows)
        vendors_seen = sorted({str(row.get("edr_vendor", "")) for row in rows if row.get("edr_vendor")})
        candidates: list[dict[str, Any]] = []
        for vendor in vendors_seen:
            candidates.extend(mutation_candidates(rows, vendor))
        summary["candidates"] = candidates
    try:
        summary["event"] = emit_campaign_complete(manifest, rows)
    except Exception as exc:
        summary["event"] = {"error": str(exc)[:200]}
    try:
        campaign_id = str(manifest.get("campaign_id", "") or "campaign")
        path = _feedback_dir() / f"{campaign_id}_feedback.json"
        payload = {
            "campaign_id": campaign_id,
            "generated_at": time.time(),
            "manifest": dict(manifest),
            "rows": rows,
            "tasks": out,
            "epoch_curve": summary["curve"],
            "mutation_candidates": summary["candidates"],
            "event": summary["event"],
        }
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        summary["artifact"] = str(path)
    except Exception:
        summary["artifact"] = ""
    return summary


__all__ = [
    "CAMPAIGN_EVENT_KIND",
    "CAMPAIGN_EVENT_ID",
    "configured_vendors",
    "emit_campaign_complete",
    "epoch_curve",
    "finalize_campaign",
    "finalize_task",
    "loop_metrics_row",
    "mutation_candidates",
    "poll_loop_alerts",
]
