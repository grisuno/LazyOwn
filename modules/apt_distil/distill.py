"""Distil task traffic, intents and EDR observations into experience attempts."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from modules.apt_distil import store
from modules.apt_distil.fingerprint import normalize_action_id, scenario_fingerprint

_EVENTLOG_ALERT_RE = re.compile(
    r"(?i)\b(?:defender|windefend|msmpeng|edr|falcon|sentinel|crowdstrike|elastic|wazuh|alert|blocked|quarantine|"
    r"detected|malicious|trojan|suspicious)\b"
)
_EVENTLOG_ROW_RE = re.compile(r"(?m)^\s*\d{4}-\d{2}-\d{2}|\b(?:EventID|Level|Provider|Security)\b")


def _phase_for_verb(verb: str) -> str:
    key = str(verb or "").strip().lower()
    if not key:
        return ""
    try:
        from modules.verb_manifest import manifest_for

        manifest = manifest_for(key)
        phase = str(getattr(manifest, "phase", "") or "") if manifest else ""
        if phase:
            return phase
    except Exception:
        pass
    try:
        from modules.lazy_cli_bridge import phase_for

        return str(phase_for(key) or "")
    except Exception:
        return ""


def _command_failed(output: str) -> bool:
    try:
        from modules.reference_corpus.planner_priors import command_failed

        return command_failed(output)
    except Exception:
        lowered = str(output or "").lower()
        return not str(output or "").strip() or any(
            marker in lowered
            for marker in ("connection refused", "timed out", "permission denied", "command not found", "error")
        )


def _traffic_rows(task_id: str, sessions_dir: Path | str | None = None) -> list[dict[str, Any]]:
    try:
        from modules.chain_distill import locate_traces

        _exp, traffic = locate_traces(task_id, sessions_dir)
    except Exception:
        return []
    if traffic is None or not Path(traffic).is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        raw_lines = Path(traffic).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in raw_lines[-5000:]:
        text = line.strip()
        if not text:
            continue
        try:
            import json

            row = json.loads(text)
        except Exception:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _verification_meta(node: Mapping[str, Any]) -> dict[str, Any]:
    meta = node.get("meta") or {}
    return {
        "status": str(meta.get("status", "") or ""),
        "vstate": str(meta.get("vstate", "") or ""),
        "level": str(meta.get("level", "") or ""),
        "poe_level": int(meta.get("poe_level", 0) or 0),
        "verification": str(meta.get("verification", "") or ""),
    }


def _intent_attempts(task_id: str, fp: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        from modules.lazy_loop import ExplorationGraph

        graph = ExplorationGraph(task_id)
    except Exception:
        return []
    nodes = {node.node_id: node for node in graph.list()}
    produced: dict[int, set[str]] = {}
    try:
        for edge in graph.edges:
            if str(getattr(edge, "kind", "")) in ("yields", "proves"):
                produced.setdefault(int(edge.src), set()).add(str(getattr(nodes.get(int(edge.dst)), "kind", "")))
    except Exception:
        pass
    rows: list[dict[str, Any]] = []
    for node in graph.list("intent"):
        state = str(node.state or "")
        if state not in ("done", "blocked", "exhausted", "timeout", "failed", "stopped"):
            continue
        action_id = normalize_action_id(str(node.text or ""))
        if not action_id:
            continue
        kinds = produced.get(int(node.node_id), set())
        success = state == "done" and bool(kinds)
        if state == "done" and not kinds:
            outcome = store.OUTCOME_NEUTRAL
        else:
            outcome = store.OUTCOME_SUCCESS if success else store.OUTCOME_FAILURE
        rows.append(
            {
                "task_id": task_id,
                "intent_id": int(node.node_id),
                "scenario_key": fp["scenario_key"],
                "gym_id": fp.get("gym_id", ""),
                "scenario": fp.get("scenario", ""),
                "edr_profile": fp.get("edr_profile", ""),
                "phase": "planning",
                "action_kind": "intent",
                "action_id": action_id,
                "outcome": outcome,
                "success": success,
                "detected": False,
                "evidence_digest": hashlib.sha256(f"{task_id}:{node.node_id}:{state}".encode()).hexdigest()[:16],
                "metadata": {"state": state, "yield_kinds": sorted(kinds)},
            }
        )
    return rows


def ingest_task(
    task_id: str,
    *,
    sessions_dir: Path | str | None = None,
    context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Distil one loop task into scenario experience attempts.

    Args:
        task_id: Loop task id.
        sessions_dir: Sessions root override.
        context: Optional explicit fingerprint fields (``gym_id``, ``scenario``,
            ``edr_profile``, ``services``).

    Returns:
        Summary with scenario fingerprint and inserted row counts.
    """
    from modules.lazy_loop import TaskStore

    record = TaskStore().get(str(task_id)) or {}
    override = {
        key: value
        for key, value in dict(context or {}).items()
        if key in ("services", "gym_id", "scenario", "edr_profile")
    }
    fp = scenario_fingerprint(record, task_id=str(task_id), sessions_dir=sessions_dir, **override)
    rows: list[dict[str, Any]] = []
    for row in _traffic_rows(task_id, sessions_dir):
        command = str(row.get("command", "") or "")
        if not command.strip():
            continue
        action_id = normalize_action_id(command)
        if not action_id:
            continue
        output = str(row.get("output", "") or "")
        failed = not output.strip() or _command_failed(output)
        verb = command.strip().split()[0].lower()
        meta = row.get("meta") if isinstance(row.get("meta"), Mapping) else {}
        detected = bool(row.get("detected", False) or meta.get("detected", False))
        digest = str(row.get("digest", "") or hashlib.sha256(command.encode()).hexdigest()[:12])
        rows.append(
            {
                "task_id": task_id,
                "intent_id": int(meta.get("intent", 0) or 0),
                "scenario_key": fp["scenario_key"],
                "gym_id": fp.get("gym_id", ""),
                "scenario": fp.get("scenario", ""),
                "edr_profile": fp.get("edr_profile", ""),
                "phase": _phase_for_verb(verb),
                "action_kind": "verb",
                "action_id": action_id,
                "outcome": store.OUTCOME_FAILURE if failed else store.OUTCOME_SUCCESS,
                "success": not failed,
                "detected": detected,
                "detection_source": "traffic" if detected else "",
                "wall_seconds": float(row.get("duration", 0.0) or 0.0),
                "commands": 1,
                "steps": 1,
                "tokens": 0,
                "evidence_digest": digest,
                "metadata": {"verb": verb, "kind": str(row.get("kind", "") or "")},
            }
        )
    rows.extend(_intent_attempts(task_id, fp))
    inserted = store.record_attempts(rows)
    return {"task_id": str(task_id), "scenario_key": fp["scenario_key"], "scenario": fp, "candidates": len(rows), "stored": inserted}


def record_task(task_id: str, *, sessions_dir: Path | str | None = None) -> dict[str, Any]:
    """Terminal hook wrapper: ingest with fail-soft behavior.

    Args:
        task_id: Terminal task id.
        sessions_dir: Sessions root override.

    Returns:
        Ingest summary, or an error summary when ingestion failed.
    """
    try:
        return ingest_task(task_id, sessions_dir=sessions_dir)
    except Exception as exc:
        return {"task_id": str(task_id), "error": str(exc)[:200], "stored": 0}


def record_edr_observation(
    task_id: str,
    *,
    activity: str,
    detected: bool,
    alert_text: str = "",
    edr_profile: str = "",
    source: str = "edr_eventlog",
    priority: int = 1,
    context: Mapping[str, Any] | None = None,
    path: Path | str | None = None,
) -> bool:
    """Record one action with its empirical EDR detection outcome.

    Args:
        task_id: Owning task id.
        activity: Command/technique/chain that was observed.
        detected: True when the EDR/AV alerted, blocked or quarantined.
        alert_text: Optional alert/event-log text (bounded, not stored raw).
        edr_profile: EDR key; defaults to the configured active profile.
        source: Detection source label.
        priority: Higher priority replaces a lower-priority detection row.
        context: Optional fingerprint overrides.

    Returns:
        True when the attempt was inserted.
    """
    from modules.lazy_loop import TaskStore

    record = TaskStore().get(str(task_id)) or {}
    override = {
        key: value
        for key, value in dict(context or {}).items()
        if key in ("services", "gym_id", "scenario")
    }
    fp = scenario_fingerprint(record, task_id=str(task_id), edr_profile=edr_profile, **override)
    action_id = normalize_action_id(activity)
    if not action_id:
        return False
    digest = hashlib.sha256(f"{source}:{action_id}:{bool(detected)}:{alert_text[:120]}".encode()).hexdigest()[:16]
    row = {
        "task_id": str(task_id),
        "scenario_key": fp["scenario_key"],
        "gym_id": fp.get("gym_id", ""),
        "scenario": fp.get("scenario", ""),
        "edr_profile": fp.get("edr_profile", ""),
        "phase": _phase_for_verb(action_id.split()[0] if action_id.split() else ""),
        "action_kind": "verb",
        "action_id": action_id,
        "outcome": store.OUTCOME_FAILURE if detected else store.OUTCOME_SUCCESS,
        "success": not bool(detected),
        "detected": bool(detected),
        "detection_source": str(source or "")[:80],
        "evidence_digest": digest,
        "metadata": {
            "alert_excerpt": str(alert_text or "")[:160],
            "priority": int(priority or 1),
            "edr_profile": fp.get("edr_profile", ""),
        },
    }
    return store.record_attempt(row, path=path)


def record_edr_text(
    task_id: str,
    text: str,
    *,
    activity: str = "eventlog",
    edr_profile: str = "",
    source: str = "edr_eventlog",
    context: Mapping[str, Any] | None = None,
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Parse EDR/event-log text and record detection observations.

    Args:
        task_id: Owning task id.
        text: Captured event-log/alerts output.
        activity: Fallback action label when no specific alert line is found.
        edr_profile: EDR catalogue key.
        source: Detection source label.
        context: Optional fingerprint overrides.

    Returns:
        Mapping with ``alerts``, ``recorded`` and ``detected``.
    """
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    matches = [line for line in lines if _EVENTLOG_ALERT_RE.search(line)]
    if not matches and lines and _EVENTLOG_ROW_RE.search(text or ""):
        matches = lines[:3]
    recorded = 0
    for line in matches[:20]:
        if record_edr_observation(
            task_id,
            activity=activity,
            detected=True,
            alert_text=line,
            edr_profile=edr_profile,
            source=source,
            context=context,
            path=path,
        ):
            recorded += 1
    return {"alerts": len(matches), "recorded": recorded, "detected": bool(matches)}


__all__ = [
    "ingest_task",
    "record_edr_observation",
    "record_edr_text",
    "record_task",
]
