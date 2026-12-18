"""Adapters that feed CTF captures and EDR event logs into apt_distil."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from modules.apt_distil import store
from modules.apt_distil.distill import record_edr_text
from modules.apt_distil.fingerprint import scenario_fingerprint


def active_task_id() -> str:
    """Return the newest running or updated loop task id, or empty string."""
    try:
        from modules.lazy_loop import TaskStore

        tasks = list(TaskStore().list() or [])
    except Exception:
        return ""
    running = [task for task in tasks if str(task.get("status", "")) == "running"]
    pool = running or tasks
    if not pool:
        return ""
    best = max(pool, key=lambda task: float(task.get("updated", 0.0) or 0.0))
    return str(best.get("task_id", "") or "")


def _db_path_for_sessions(sessions_dir: str | Path | None) -> Path | None:
    return (Path(sessions_dir) / "apt_distil" / "experience.db") if sessions_dir is not None else None


def record_ctf_capture(record: Mapping[str, Any], *, sessions_dir: str | Path | None = None) -> bool:
    """Record one CTF capture/failure as a gym-vector experience attempt.

    Args:
        record: Stored CTF record (or a synthetic record for failed attempts).
        sessions_dir: Sessions root override used to isolate the database in
            tests and replay runs.

    Returns:
        True when a new attempt row was inserted.
    """
    vuln_id = str(record.get("vuln_id", "") or "").strip()
    if not vuln_id:
        return False
    capture_status = str(record.get("status", "") or "").strip().lower()
    success = capture_status == "captured"
    record_context = {"target": str(record.get("target", "") or "")}
    fp = scenario_fingerprint(record_context)
    action_id = " ".join(
        part for part in (vuln_id, str(record.get("name", "") or ""), str(record.get("service", "") or "")) if part
    )[:240]
    row = {
        "task_id": str(record.get("task_id", "") or ""),
        "scenario_key": fp["scenario_key"],
        "gym_id": fp.get("gym_id", ""),
        "scenario": fp.get("scenario", ""),
        "edr_profile": fp.get("edr_profile", ""),
        "phase": "exploit",
        "action_kind": "gym_vector",
        "action_id": action_id,
        "outcome": store.OUTCOME_SUCCESS if success else store.OUTCOME_FAILURE,
        "success": success,
        "detected": False,
        "commands": 1,
        "steps": 1,
        "evidence_digest": str(record.get("captured_at", "") or vuln_id)[:80],
        "metadata": {
            "vuln_id": vuln_id,
            "cve": str(record.get("cve", "") or ""),
            "severity": str(record.get("severity", "") or ""),
            "capture": capture_status,
            "matched_checkers": list(record.get("matched_checkers", []) or []),
        },
    }
    return store.record_attempt(row, path=_db_path_for_sessions(sessions_dir))


def record_winbox_eventlogs(
    output: str,
    *,
    task_id: str = "",
    edr_profile: str = "",
    activity: str = "winbox eventlog",
    sessions_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Parse WinBox event-log output and record EDR detection observations.

    Args:
        output: Raw guest event-log text.
        task_id: Owning task; resolved to the active task when omitted.
        edr_profile: EDR catalogue key; defaults to configured active profile.
        activity: Action label recorded for matched alerts.
        sessions_dir: Sessions root override.

    Returns:
        Mapping with ``alerts``, ``recorded`` and ``detected``.
    """
    resolved_task = str(task_id or "") or active_task_id() or "winbox"
    return record_edr_text(
        resolved_task,
        str(output or ""),
        activity=activity,
        edr_profile=edr_profile,
        source="winbox_eventlog",
        path=_db_path_for_sessions(sessions_dir),
    )


def record_edr_alert(
    task_id: str,
    activity: str,
    alert_text: str = "",
    *,
    edr_profile: str = "",
    source: str = "edr_alert",
    detected: bool = True,
    sessions_dir: str | Path | None = None,
) -> bool:
    """Record one explicit EDR alert/block observation for a task."""
    from modules.apt_distil.distill import record_edr_observation

    return record_edr_observation(
        task_id or active_task_id() or "operator",
        activity=activity,
        detected=detected,
        alert_text=alert_text,
        edr_profile=edr_profile,
        source=source,
    )


__all__ = [
    "active_task_id",
    "record_ctf_capture",
    "record_edr_alert",
    "record_winbox_eventlogs",
]
