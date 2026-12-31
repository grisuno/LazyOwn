"""Correlate real EDR alerts against per-task loop audit timelines.

Joins ``detection_events.jsonl`` (vendor-attributed EDR alerts) with the
per-task command timelines recorded by :mod:`modules.loop_audit`, so each
attacker task gets its own time-to-detection, detection trigger and
containment verdict against the real EDR — instead of one undifferentiated
alert stream for ten parallel personas on the same range.

Matching prefers an alert's ``task_id`` attribution tag, then falls back to
``host``; shared-range host collisions stay explicit.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from modules.loop.ttp_metrics import load_detection_events
from modules.loop_audit import timeline

DETECTION_EVENTS_FILE = "detection_events.jsonl"
_ACTION_KINDS = ("command", "run_start")


def task_first_action(task_id: str) -> float:
    """Return the epoch of one task's first attacker action.

    Args:
        task_id: Loop task identifier.

    Returns:
        Epoch seconds of the first ``command``/``run_start`` event, or 0.0
        when the task has no timeline yet.
    """
    events = timeline(task_id)
    for event in events:
        if event.get("kind") in _ACTION_KINDS:
            try:
                return float(event.get("ts", 0.0))
            except (TypeError, ValueError):
                return 0.0
    return float(events[0].get("ts", 0.0)) if events else 0.0


def task_target(task_id: str) -> str:
    """Return one task's target host from its run_start event."""
    events = timeline(task_id)
    for event in events:
        if event.get("kind") == "run_start":
            return str((event.get("row") or {}).get("target", "") or "")
    return ""


def match_alerts(
    alerts: list[dict[str, Any]],
    task_id: str,
    host: str = "",
) -> list[dict[str, Any]]:
    """Return the alerts attributable to one task.

    Args:
        alerts: Detection-event mappings.
        task_id: Task identifier; matched against the alert ``task_id`` tag.
        host: Target host fallback match.

    Returns:
        Alerts whose ``task_id`` equals the task, or (when untagged) whose
        ``host`` equals the target, sorted oldest first.
    """
    tagged = [alert for alert in alerts if str(alert.get("task_id", "") or "").strip() == str(task_id).strip()]
    if tagged:
        return sorted(tagged, key=lambda row: float(row.get("ts", 0.0)))
    if host:
        matched = [
            alert
            for alert in alerts
            if str(alert.get("host", "") or "").strip().lower() == str(host).strip().lower()
        ]
        return sorted(matched, key=lambda row: float(row.get("ts", 0.0)))
    return []


def blocked_commands(task_id: str) -> int:
    """Count the task's blocked/failed command events."""
    events = timeline(task_id)
    blocked = 0
    for event in events:
        if event.get("kind") != "command":
            continue
        row = event.get("row") or {}
        if not row.get("ok", True):
            blocked += 1
    return blocked


def correlate_task(
    task_id: str,
    alerts: list[dict[str, Any]],
    *,
    host: str = "",
) -> dict[str, Any]:
    """Correlate one task against the EDR alert stream.

    Args:
        task_id: Loop task identifier.
        alerts: Detection-event mappings.
        host: Target host fallback for alert matching.

    Returns:
        Mapping with ``task_id``, ``persona``, ``first_action_ts``,
        ``first_alert_ts``, ``ttd_sec``, ``detection_trigger``,
        ``alert_count``, ``blocked_commands`` and ``containment``.
    """
    first_action = task_first_action(task_id)
    matched = match_alerts(alerts, task_id, host=host or task_target(task_id))
    first_alert = matched[0] if matched else None
    first_alert_ts = float(first_alert.get("ts", 0.0)) if first_alert else None
    ttd = None
    if first_alert_ts is not None and first_action:
        ttd = round(max(0.0, first_alert_ts - first_action), 3)
    blocked = blocked_commands(task_id)
    if blocked:
        containment = "blocked"
    elif first_alert_ts is not None:
        containment = "alerted"
    else:
        containment = "missed"
    persona = ""
    for alert in matched:
        if alert.get("persona"):
            persona = str(alert["persona"])
            break
    return {
        "task_id": task_id,
        "persona": persona,
        "first_action_ts": first_action,
        "first_alert_ts": first_alert_ts,
        "ttd_sec": ttd,
        "detection_trigger": str((first_alert or {}).get("rule_id", "") or (first_alert or {}).get("sigma", "") or ""),
        "vendor": str((first_alert or {}).get("vendor", "") or ""),
        "alert_count": len(matched),
        "blocked_commands": blocked,
        "containment": containment,
    }


def correlate_campaign(
    task_ids: list[str],
    *,
    alerts_path: str | Path | None = None,
) -> dict[str, Any]:
    """Correlate a whole campaign of tasks against one EDR alert stream.

    Args:
        task_ids: Loop task identifiers to correlate.
        alerts_path: Optional detection-events JSONL path.

    Returns:
        Mapping with ``rows`` (one per task), ``summary`` (counts, mean TTD,
        containment tallies) and ``alerts`` count.
    """
    alerts = load_detection_events(alerts_path)
    rows = [correlate_task(task_id, alerts) for task_id in task_ids]
    ttds = [row["ttd_sec"] for row in rows if row["ttd_sec"] is not None]
    containment = {"blocked": 0, "alerted": 0, "missed": 0}
    for row in rows:
        containment[row["containment"]] = containment.get(row["containment"], 0) + 1
    return {
        "rows": rows,
        "summary": {
            "tasks": len(task_ids),
            "detected": sum(1 for row in rows if row["ttd_sec"] is not None),
            "mean_ttd_sec": round(sum(ttds) / len(ttds), 3) if ttds else None,
            "min_ttd_sec": min(ttds) if ttds else None,
            "max_ttd_sec": max(ttds) if ttds else None,
            "containment": containment,
        },
        "alerts": len(alerts),
    }


__all__ = [
    "DETECTION_EVENTS_FILE",
    "correlate_campaign",
    "correlate_task",
    "match_alerts",
    "task_first_action",
    "task_target",
]
