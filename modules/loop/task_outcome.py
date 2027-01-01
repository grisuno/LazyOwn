"""Production and cost baseline for one loop task.

The outcome is the measurement layer for later self-improvement comparisons:
it records what a task produced (findings by disposition and severity, retest
verdicts, intents settled) and what it cost (tokens, tool calls, wall time,
skill misses). It changes no agent behaviour and is safe to read at any time.
"""

from __future__ import annotations

import json
from collections import Counter

from core.atomic_store import append_jsonl, read_jsonl

OUTCOMES_FILE = "outcomes.jsonl"


def _store_path(name: str):
    """Resolve a loop store path through the host seam."""
    from modules.loop.paths import store_path

    return store_path(name)


def _traffic_count(task_id: str) -> int:
    """Count traffic rows for one task without loading their bodies."""
    path = _store_path(f"traffic_{task_id}.jsonl")
    try:
        return len(read_jsonl(path))
    except Exception:
        return 0


def build(task_id: str) -> dict:
    """Return the outcome snapshot for one task.

    Args:
        task_id: Loop task identifier.

    Returns:
        JSON-ready mapping with findings, intents, budget, tokens, skill usage
        and wall time.
    """
    from modules.lazy_loop import ActivityLog, Budget, ExplorationGraph, TaskStore
    from modules.loop.tokens import TokenLedger
    from modules.loop.vocabulary import EXPLORATION_TERMINAL_STATES

    store = TaskStore()
    record = store.get(task_id) or {}
    graph = ExplorationGraph(task_id)
    findings = graph.list("finding")
    by_status: Counter = Counter(str(node.meta.get("status", "") or "unidentified") for node in findings)
    by_severity: Counter = Counter(str(node.meta.get("severity", "") or "unrated") for node in findings)
    retest: Counter = Counter(
        str(node.meta.get("retest_verdict", "") or node.meta.get("verdict", ""))
        for node in findings
        if node.meta.get("retest_verdict") or node.meta.get("verdict")
    )
    intents = graph.list("intent")
    by_state: Counter = Counter(str(node.state) for node in intents)
    terminal = sum(1 for node in intents if node.state in EXPLORATION_TERMINAL_STATES)
    try:
        tokens = TokenLedger().usage(task_id)
    except Exception:
        tokens = {"prompt": 0, "completion": 0, "total": 0}
    try:
        from modules.loop import skill_usage

        skills = skill_usage.summary()
        gaps = skill_usage.gaps(5)
    except Exception:
        skills, gaps = {"calls": 0, "misses": 0}, []
    try:
        from modules.loop import lessons

        lesson_count = len(lessons.task_rows(task_id, 200))
    except Exception:
        lesson_count = 0
    activity = ActivityLog(task_id)
    prompts: dict = {}
    prompts_error = ""
    try:
        from modules.loop import loop_prompts

        prompts = loop_prompts.active_manifest()
    except Exception as exc:
        prompts_error = f"{type(exc).__name__}: {exc}"[:200]
        prompts = {"error": prompts_error}
        import logging

        logging.getLogger(__name__).warning("prompt manifest unavailable for outcome %s: %s", task_id, exc)
    created = float(record.get("created", 0.0) or 0.0)
    updated = float(record.get("updated", 0.0) or 0.0)
    budget = Budget(store)
    return {
        "task_id": task_id,
        "goal": str(record.get("goal", ""))[:300],
        "status": str(record.get("status", "")),
        "created": created,
        "updated": updated,
        "wall_seconds": max(0.0, round(updated - created, 1)) if created and updated else 0.0,
        "findings": {
            "total": len(findings),
            "by_status": dict(sorted(by_status.items())),
            "by_severity": dict(sorted(by_severity.items())),
            "retest": dict(sorted(retest.items())),
        },
        "intents": {
            "total": len(intents),
            "terminal": terminal,
            "by_state": dict(sorted(by_state.items())),
        },
        "budget": {"limits": budget.limits(task_id), "used": budget.usage(task_id)},
        "tokens": tokens,
        "activity_records": activity.count(),
        "traffic_records": _traffic_count(task_id),
        "skills": {"calls": skills.get("calls", 0), "misses": skills.get("misses", 0), "top_gaps": gaps},
        "lessons": lesson_count,
        "prompts": prompts,
        "prompts_error": prompts_error,
    }


def persist(task_id: str) -> dict:
    """Append one outcome snapshot to the per-campaign outcome log.

    Args:
        task_id: Loop task identifier.

    Returns:
        The persisted outcome mapping.
    """
    outcome = build(task_id)
    append_jsonl(_store_path(OUTCOMES_FILE), [outcome])
    try:
        from modules.apt_distil import record_task

        record_task(task_id)
    except Exception:
        pass
    try:
        from modules.apt_distil.epochs import record_auto_epoch

        record_auto_epoch(task_id)
    except Exception:
        pass
    return outcome


def latest(task_id: str) -> dict:
    """Return the last persisted outcome for one task, or an empty mapping."""
    try:
        rows = read_jsonl(_store_path(OUTCOMES_FILE))
    except Exception:
        return {}
    for row in reversed(rows):
        if str(row.get("task_id", "")) == task_id:
            return row
    return {}


def render(task_id: str, persisted: bool = False) -> str:
    """Render the outcome as indented JSON."""
    payload = latest(task_id) if persisted else build(task_id)
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)
