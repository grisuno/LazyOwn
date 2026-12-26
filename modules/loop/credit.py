"""Campaign-level credit assignment over world-model rank progress.

The worker records a before/after snapshot of the engagement world model for
every intent together with tokens, wall time, detections and outcome. Rows
land in ``sessions/lazy/credit.jsonl``; a fitted shrinkage model can then rank
future intents by expected rank delta instead of relying only on per-tool
success counters. Recording is passive by default; enforcement is opt-in.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import append_jsonl, read_jsonl
from modules.loop import credit_model, paths

CREDIT_FILE = "credit.jsonl"
RECONCILE_FILE = "credit_reconciliations.jsonl"
MODEL_FILE = "credit_model.json"
MAX_ROWS = 5000
ESTIMATED_CHARS_PER_TOKEN = 4
_STATE_RANK = {
    "unscanned": 0,
    "scanned": 1,
    "enumerated": 2,
    "exploited": 3,
    "owned": 4,
}
_TECHNIQUE_RE = re.compile(r"\bT\d{4}(?:\.\d{3})?\b")


def _config() -> dict[str, Any]:
    """Return merged credit settings with passive defaults."""
    defaults = {"enabled": True, "mode": "observe", "min_samples": 50, "prior_weight": 5.0}
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("credit") or {})
    except Exception:
        pass
    mode = str(defaults.get("mode", "observe") or "observe").lower()
    defaults["mode"] = mode if mode in ("observe", "enforce", "off") else "observe"
    defaults["enabled"] = bool(defaults.get("enabled", True)) and defaults["mode"] != "off"
    return defaults


def credit_path() -> Path:
    """Return the per-loop credit JSONL path."""
    return paths.store_path(CREDIT_FILE)


def model_path() -> Path:
    """Return the fitted credit-model JSON path."""
    return paths.store_path(MODEL_FILE)


def _host_rank(host: Mapping[str, Any] | Any) -> int:
    """Return the numeric host rank from a snapshot host mapping."""
    if isinstance(host, Mapping):
        state = str(host.get("state", "") or "").lower()
    else:
        state = str(getattr(host, "state", "") or "").lower()
    if state in _STATE_RANK:
        return _STATE_RANK[state]
    try:
        return int(state)
    except ValueError:
        return 0


def world_rank_total(snapshot: Mapping[str, Any] | None) -> int:
    """Sum world-model host ranks from one snapshot.

    Args:
        snapshot: Mapping containing a ``hosts`` mapping.

    Returns:
        Sum of host state ranks.
    """
    hosts = (snapshot or {}).get("hosts") if isinstance(snapshot, Mapping) else None
    if not isinstance(hosts, Mapping):
        return 0
    return sum(_host_rank(host) for host in hosts.values())


def snapshot_world(model: Any | None = None) -> dict[str, Any]:
    """Capture a plain world-model snapshot, fail-soft to an empty mapping.

    Args:
        model: Optional WorldModel instance for tests.

    Returns:
        Snapshot mapping with ``rank_total`` and ``hosts``.
    """
    try:
        if model is None:
            from modules.world_model import WorldModel

            model = WorldModel()
        snapshot = dict(model.snapshot() or {})
        snapshot["rank_total"] = world_rank_total(snapshot)
        return snapshot
    except Exception:
        return {"hosts": {}, "rank_total": 0}


def phase_name(snapshot: Mapping[str, Any] | None) -> str:
    """Return engagement phase from a snapshot or ``unknown``."""
    return str((snapshot or {}).get("phase", "unknown") or "unknown")


def intent_features(intent_text: str, snapshot: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build model features for one intent from text and world snapshot.

    Args:
        intent_text: Intent summary.
        snapshot: Optional world snapshot.

    Returns:
        Feature mapping with ``action_family``, ``phase``, technique IDs and
        target count.
    """
    hosts = (snapshot or {}).get("hosts") if isinstance(snapshot, Mapping) else {}
    try:
        from modules.loop_ai_bridge import intent_tool_class

        family = intent_tool_class(intent_text) or "unknown"
    except Exception:
        family = "unknown"
    return {
        "action_family": family,
        "phase": phase_name(snapshot),
        "techniques": sorted(set(_TECHNIQUE_RE.findall(str(intent_text or "").upper()))),
        "hosts_seen": len(hosts) if isinstance(hosts, Mapping) else 0,
    }


def begin_intent(task_id: str, intent_id: int, intent_text: str = "", model: Any | None = None) -> dict[str, Any]:
    """Capture the before-state for one worker intent.

    Args:
        task_id: Loop task identifier.
        intent_id: Exploration graph intent node ID.
        intent_text: Intent summary for feature extraction.
        model: Optional injected WorldModel.

    Returns:
        Context mapping passed back to :func:`finish_intent`.
    """
    snapshot = snapshot_world(model)
    return {
        "task_id": str(task_id or ""),
        "intent_id": int(intent_id or 0),
        "intent": str(intent_text or "")[:300],
        "started": time.time(),
        "before_rank": int(snapshot.get("rank_total", 0) or 0),
        "snapshot": snapshot,
        "features": intent_features(intent_text, snapshot),
    }


def finish_intent(
    context: Mapping[str, Any],
    *,
    outcome: Mapping[str, Any] | None = None,
    transcripts: Iterable[tuple[str, str]] | list[Any] | None = None,
    detections: int = 0,
    tokens: int = 0,
    model: Any | None = None,
    persist: bool | None = None,
) -> dict[str, Any] | None:
    """Record one completed intent's rank delta and cost.

    Args:
        context: Mapping from :func:`begin_intent`.
        outcome: Worker outcome mapping.
        transcripts: Executed ``(command, output)`` pairs.
        detections: Detection events observed during the intent.
        tokens: Explicit token count; estimated from transcripts when zero.
        model: Optional injected WorldModel for the after snapshot.
        persist: Override config persistence toggle.

    Returns:
        The persisted row, or ``None`` when disabled or on I/O failure.
    """
    config = _config()
    if not config.get("enabled", True):
        return None
    after = snapshot_world(model)
    before_rank = int(context.get("before_rank", 0) or 0)
    after_rank = int(after.get("rank_total", 0) or 0)
    transcript_list = list(transcripts or [])
    estimated = tokens or max(0, sum(len(str(cmd)) + len(str(out)) for cmd, out in transcript_list) // ESTIMATED_CHARS_PER_TOKEN)
    row: dict[str, Any] = {
        "ts": time.time(),
        "task_id": str(context.get("task_id", "")),
        "intent_id": int(context.get("intent_id", 0) or 0),
        "intent": str(context.get("intent", ""))[:300],
        "features": dict(context.get("features") or {}),
        "before_rank": before_rank,
        "after_rank": after_rank,
        "delta_rank": after_rank - before_rank,
        "tokens": int(estimated),
        "wall_seconds": round(max(0.0, time.time() - float(context.get("started", time.time()) or time.time())), 3),
        "detections": int(detections or 0),
        "commands": len(transcript_list),
        "outcome": str((outcome or {}).get("state", "") or ""),
        "facts": int((outcome or {}).get("facts", 0) or 0),
        "findings": int((outcome or {}).get("findings", 0) or 0),
        "mode": config.get("mode", "observe"),
    }
    if persist is None:
        persist = True
    if persist:
        try:
            target = credit_path()
            append_jsonl(target, [row])
            paths.restrict_file(target)
            rows = read_rows()
            if len(rows) > MAX_ROWS:
                target.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in rows[-MAX_ROWS:]))
        except Exception:
            return None
    return row


def read_rows(limit: int = 0) -> list[dict[str, Any]]:
    """Read valid credit rows oldest-to-newest.

    Args:
        limit: Optional trailing row cap.

    Returns:
        List of credit row mappings.
    """
    try:
        rows = [dict(row) for row in read_jsonl(credit_path()) if isinstance(row, Mapping)]
    except Exception:
        return []
    if limit and limit > 0:
        rows = rows[-int(limit) :]
    return rows


def train(rows: Iterable[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Fit the credit model from rows and persist it.

    Args:
        rows: Optional rows; loaded from the ledger when None.

    Returns:
        Fitted model mapping.
    """
    source = list(rows) if rows is not None else read_rows()
    model = credit_model.fit(source)
    model["trained_at"] = time.time()
    try:
        target = model_path()
        target.write_text(json.dumps(model, indent=2, sort_keys=True), encoding="utf-8")
        paths.restrict_file(target)
    except Exception:
        pass
    return model


def load_model() -> dict[str, Any]:
    """Load the persisted credit model, returning an empty model when absent."""
    try:
        target = model_path()
        if not target.is_file():
            return credit_model.fit([])
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else credit_model.fit([])
    except Exception:
        return credit_model.fit([])


def rank_candidates(
    summaries: Iterable[str],
    *,
    task_id: str = "",
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, float]:
    """Return bounded priority adjustments for candidate summaries.

    In observe mode the adjustments are computed and returned for logging
    but callers must not apply them. In enforce mode they are applied only
    after ``min_samples`` observations.

    Args:
        summaries: Candidate summaries.
        task_id: Task identifier (for observability).
        snapshot: Optional world snapshot (defaults to current model).

    Returns:
        Mapping summary -> priority adjustment (empty unless enforcing).
    """
    config = _config()
    if not config.get("enabled", True):
        return {}
    items = list(summaries)
    if not items:
        return {}
    model = load_model()
    world = snapshot if snapshot is not None else snapshot_world()
    features = {summary: intent_features(summary, world) for summary in items}
    predictions = credit_model.rank_adjustments(model, items, features)
    if config.get("mode") != "enforce":
        return {}
    min_samples = int(config.get("min_samples", 50) or 50)
    if not credit_model.should_enforce(model, min_samples=min_samples):
        return {}
    return {summary: float(prediction["adjustment"]) for summary, prediction in predictions.items()}


def reconcile_task(task_id: str) -> dict[str, Any]:
    """Record a terminal reconciliation summary for one task.

    Args:
        task_id: Loop task identifier.

    Returns:
        Reconciliation mapping with row count and total rank delta.
    """
    rows = [row for row in read_rows() if str(row.get("task_id", "")) == str(task_id or "")]
    total_delta = sum(int(row.get("delta_rank", 0) or 0) for row in rows)
    total_tokens = sum(int(row.get("tokens", 0) or 0) for row in rows)
    total_detections = sum(int(row.get("detections", 0) or 0) for row in rows)
    entry = {
        "ts": time.time(),
        "task_id": str(task_id or ""),
        "intents": len(rows),
        "total_delta_rank": total_delta,
        "total_tokens": total_tokens,
        "total_detections": total_detections,
    }
    try:
        target = paths.store_path(RECONCILE_FILE)
        append_jsonl(target, [entry])
    except Exception:
        pass
    return entry


def report(limit: int = 200) -> dict[str, Any]:
    """Return model summary and recent rows for the operator CLI."""
    rows = read_rows(limit=limit)
    model = credit_model.fit(rows)
    return {
        "rows": len(rows),
        "config": _config(),
        "model": model,
        "recent": rows[-10:],
    }


def export_rows(path: str | Path | None = None, limit: int = 0) -> str:
    """Export credit rows as JSONL and return the destination path.

    Args:
        path: Optional destination path (defaults to loop store).
        limit: Optional trailing row cap.

    Returns:
        Destination path string.
    """
    rows = read_rows(limit=limit)
    destination = Path(path) if path else paths.store_path("credit_export.jsonl")
    destination.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    paths.restrict_file(destination)
    return str(destination)


__all__ = [
    "CREDIT_FILE",
    "MODEL_FILE",
    "RECONCILE_FILE",
    "begin_intent",
    "credit_path",
    "export_rows",
    "finish_intent",
    "intent_features",
    "load_model",
    "model_path",
    "rank_candidates",
    "read_rows",
    "reconcile_task",
    "report",
    "snapshot_world",
    "train",
    "world_rank_total",
]
