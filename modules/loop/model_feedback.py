"""Digest-only LLM call telemetry joined to terminal task outcomes.

The loop had two disconnected self-improvement streams: runtime metrics per
model call and task outcomes, without a stable join key. This module records
one bounded digest row per pool call in ``sessions/lazy/model_feedback.jsonl``
and appends a task-level resolution when the task settles. No prompt or reply
text is persisted: only SHA-256 digests, member/model identifiers, estimated
confidence, cost and the resolved task outcome feed calibration and LoRA
preference export.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl, read_jsonl
from modules.loop import paths

FEEDBACK_FILE = "model_feedback.jsonl"
MAX_ROWS = 5000
CONFIDENCE_RE = re.compile(r"(?i)confidence\s*[:=]\s*(0?\.\d+|1(?:\.0+)?|\d{1,3}\s*%)")


def _config() -> dict[str, Any]:
    """Return merged model-feedback settings with passive defaults."""
    defaults = {"enabled": True, "max_rows": MAX_ROWS}
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("model_feedback") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    try:
        defaults["max_rows"] = max(10, int(defaults.get("max_rows", MAX_ROWS) or MAX_ROWS))
    except (TypeError, ValueError):
        defaults["max_rows"] = MAX_ROWS
    return defaults


def feedback_path() -> Path:
    """Return the model-feedback JSONL path."""
    return paths.store_path(FEEDBACK_FILE)


def digest(text: Any) -> str:
    """Return a truncated SHA-256 digest of text (never the raw value)."""
    return hashlib.sha256(str(text or "").encode("utf-8", "replace")).hexdigest()[:24]


def estimate_confidence(reply: Any) -> float:
    """Extract a bounded confidence estimate from a reply text.

    Args:
        reply: Model reply text (not stored).

    Returns:
        Confidence in ``[0, 1]``; heuristic midpoint when not declared.
    """
    text = str(reply or "")
    match = CONFIDENCE_RE.search(text)
    if not match:
        return 0.5
    raw = match.group(1).strip()
    try:
        if raw.endswith("%"):
            value = float(raw[:-1].strip()) / 100.0
        else:
            value = float(raw)
    except ValueError:
        return 0.5
    if value > 1.0 and value <= 100.0:
        value /= 100.0
    return round(min(1.0, max(0.0, value)), 4)


def record_call(
    *,
    task_id: str = "",
    lane: str = "",
    member: str = "",
    model: str = "",
    ok: bool = False,
    prompt: str = "",
    reply: str = "",
    attempts: int = 1,
    fallback: bool = False,
    error: str = "",
    elapsed_ms: float = 0.0,
) -> dict[str, Any] | None:
    """Append one digest-only LLM call row (best-effort).

    Args:
        task_id: Owning loop task id (empty for unscoped calls).
        lane: Caller lane label (``planner``, ``worker``, ``codemode``).
        member: Pool member name.
        model: Model spec.
        ok: Whether the call returned usable output.
        prompt: Prompt text, hashed and discarded.
        reply: Reply text, hashed and discarded.
        attempts: Attempts used by the pool.
        fallback: Whether a fallback member served the call.
        error: Bounded error class text.
        elapsed_ms: Call duration in milliseconds.

    Returns:
        The persisted row, or ``None`` when disabled or on I/O failure.
    """
    config = _config()
    if not config.get("enabled", True):
        return None
    row = {
        "ts": time.time(),
        "kind": "call",
        "task_id": str(task_id or "")[:120],
        "lane": str(lane or "planner")[:40],
        "member": str(member or "")[:120],
        "model": str(model or "")[:160],
        "ok": bool(ok),
        "fallback": bool(fallback),
        "attempts": max(1, int(attempts or 1)),
        "prompt_digest": digest(prompt),
        "reply_digest": digest(reply),
        "confidence": estimate_confidence(reply) if ok else 0.0,
        "error": str(error or "")[:160],
        "elapsed_ms": max(0, int(elapsed_ms or 0)),
    }
    try:
        target = feedback_path()
        append_jsonl(target, [row])
        paths.restrict_file(target)
        rows = read_rows(limit=0)
        cap = int(config.get("max_rows", MAX_ROWS) or MAX_ROWS)
        if len(rows) > cap:
            target.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in rows[-cap:]))
            paths.restrict_file(target)
        return row
    except Exception:
        return None


def resolve_task(
    task_id: str,
    *,
    success: bool | None = None,
    score: float | None = None,
    abort_cause: str = "",
) -> dict[str, Any] | None:
    """Append a terminal resolution row for one task's LLM calls.

    Args:
        task_id: Loop task id.
        success: Whether the task met its objective.
        score: Optional continuous outcome score in ``[0, 1]``.
        abort_cause: Runtime abort cause; ``killed`` (operator stop) marks
            the resolution excluded from calibration and SFT datasets.

    Returns:
        Persisted resolution row, or ``None`` on I/O failure.
    """
    if not task_id:
        return None
    if score is None:
        score = 1.0 if success else 0.0
    try:
        value = float(score)
    except (TypeError, ValueError):
        value = 0.0
    value = min(1.0, max(0.0, value))
    cause = str(abort_cause or "")[:40]
    row = {
        "ts": time.time(),
        "kind": "resolve",
        "task_id": str(task_id)[:120],
        "success": bool(value >= 0.5 if success is None else success),
        "score": round(value, 4),
        "abort_cause": cause,
        "excluded": cause == "killed",
    }
    try:
        target = feedback_path()
        append_jsonl(target, [row])
        paths.restrict_file(target)
        return row
    except Exception:
        return None


def read_rows(limit: int = 0) -> list[dict[str, Any]]:
    """Read feedback rows (calls and resolutions) oldest-to-newest."""
    try:
        rows = [dict(row) for row in read_jsonl(feedback_path()) if isinstance(row, Mapping)]
    except Exception:
        return []
    return rows[-int(limit) :] if limit and int(limit) > 0 else rows


def resolved_calls(rows: Iterable[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Join call rows with each task's latest resolution.

    Args:
        rows: Optional source rows; loaded from the store when None.

    Returns:
        Call rows enriched with ``resolved`` (bool), ``success`` and
        ``score`` when a resolution exists for the task.
    """
    source = [dict(row) for row in rows] if rows is not None else read_rows()
    resolutions: dict[str, dict[str, Any]] = {}
    for row in source:
        if str(row.get("kind", "")) == "resolve":
            resolutions[str(row.get("task_id", ""))] = row
    joined: list[dict[str, Any]] = []
    for row in source:
        if str(row.get("kind", "")) != "call":
            continue
        task_id = str(row.get("task_id", ""))
        resolution = resolutions.get(task_id)
        enriched = dict(row)
        enriched["resolved"] = resolution is not None
        if resolution is not None:
            enriched["success"] = bool(resolution.get("success"))
            enriched["score"] = float(resolution.get("score", 0.0) or 0.0)
            enriched["abort_cause"] = str(resolution.get("abort_cause", "") or "")
            enriched["excluded"] = bool(resolution.get("excluded")) or enriched["abort_cause"] == "killed"
        else:
            enriched["excluded"] = False
        joined.append(enriched)
    return joined


def decision_records(rows: Iterable[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Return model-gate decision records from resolved task calls.

    Args:
        rows: Optional raw feedback rows.

    Returns:
        Records with ``confidence``, ``success``, ``model`` and ``member``
        ready for :mod:`modules.model_gate`.
    """
    records: list[dict[str, Any]] = []
    for row in resolved_calls(rows):
        if not row.get("resolved") or row.get("excluded"):
            continue
        records.append(
            {
                "confidence": float(row.get("confidence", 0.0) or 0.0),
                "success": bool(row.get("success", False)),
                "model": str(row.get("model", "") or ""),
                "member": str(row.get("member", "") or ""),
                "task_id": str(row.get("task_id", "") or ""),
            }
        )
    return records


def member_summary(limits: int = 500) -> dict[str, dict[str, Any]]:
    """Aggregate resolved call success by member.

    Args:
        limits: Maximum rows considered.

    Returns:
        Member -> counters/rate mapping.
    """
    out: dict[str, dict[str, Any]] = {}
    for row in resolved_calls(read_rows(limit=limits)):
        if not row.get("resolved") or row.get("excluded"):
            continue
        name = str(row.get("member", "") or "unknown")
        entry = out.setdefault(name, {"calls": 0, "successes": 0, "resolved": 0, "success_rate": 0.0})
        entry["calls"] += 1
        entry["resolved"] += 1
        entry["successes"] += 1 if row.get("success") else 0
        entry["success_rate"] = round(entry["successes"] / entry["resolved"], 4)
    return out


__all__ = [
    "FEEDBACK_FILE",
    "MAX_ROWS",
    "decision_records",
    "digest",
    "estimate_confidence",
    "feedback_path",
    "member_summary",
    "read_rows",
    "record_call",
    "resolve_task",
    "resolved_calls",
]
