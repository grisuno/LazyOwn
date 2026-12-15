"""Terminal-task lessons with explicit off, shadow and inject modes.

Loop B of the recursive-improvement contract: a closed task distils reusable
lessons from its own traffic, stores them in the local reference corpus and, in
inject mode, makes them available to later planner/worker prompts. Extraction is
evidence-gated (each lesson comes from a real failure class with a traffic
digest); a lesson is a local prior, never ground truth.

Modes:
    off: no extraction, no storage, no prompt change.
    shadow: extract and store, never inject (the default).
    inject: extract, store and let the reference-corpus prompt block include
        the ranked lessons.
"""

from __future__ import annotations

import json
from typing import Any

MODES = ("off", "shadow", "inject")
DEFAULT_MODE = "shadow"
DEFAULT_LIMIT = 20
MAX_LIMIT = 200


def config() -> dict[str, Any]:
    """Return the resolved ``loop_intel.lessons`` section."""
    try:
        from modules import orchestrator_config

        return orchestrator_config.loop_intel_config("lessons")
    except Exception:
        return {}


def mode() -> str:
    """Return the effective mode, normalising unknown values to shadow."""
    settings = config()
    if not settings.get("enabled", True):
        return "off"
    value = str(settings.get("mode", DEFAULT_MODE) or DEFAULT_MODE).strip().lower()
    return value if value in MODES else DEFAULT_MODE


def extract(task_id: str) -> list[dict[str, Any]]:
    """Derive lessons from one task's traffic trace."""
    from modules.reference_corpus import lessons_from_traffic

    return lessons_from_traffic(task_id)


def persist(lessons: list[dict[str, Any]]) -> int:
    """Append new lessons to the local corpus, deduplicated by id."""
    if not lessons:
        return 0
    from modules.reference_corpus import append_lessons, reference_root

    root = reference_root(create=True)
    if root is None:
        return 0
    return append_lessons(root, lessons)


def record_task(task_id: str) -> dict[str, Any]:
    """Extract and store one terminal task's lessons under the current mode.

    Args:
        task_id: Terminal loop task.

    Returns:
        Mapping with ``task_id``, ``mode``, ``extracted`` and ``written``.
    """
    current = mode()
    if current == "off":
        return {"task_id": task_id, "mode": current, "extracted": 0, "written": 0}
    lessons = extract(task_id)
    written = persist(lessons)
    return {"task_id": task_id, "mode": current, "extracted": len(lessons), "written": written}


def task_rows(task_id: str, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """Return stored lessons belonging to one task, newest last."""
    from modules.reference_corpus import load_lessons

    prefix = f"{task_id}:"
    rows = [row for row in load_lessons() if str(row.get("id", "")).startswith(prefix)]
    try:
        size = max(1, min(MAX_LIMIT, int(limit)))
    except (TypeError, ValueError):
        size = DEFAULT_LIMIT
    return rows[-size:]


def payload(task_id: str, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Return the lessons view for one task as JSON-ready data."""
    rows = task_rows(task_id, limit)
    return {"task_id": task_id, "mode": mode(), "count": len(rows), "lessons": rows}


def render(task_id: str, limit: int = DEFAULT_LIMIT) -> str:
    """Render :func:`payload` as compact JSON."""
    return json.dumps(payload(task_id, limit), ensure_ascii=False, default=str)
