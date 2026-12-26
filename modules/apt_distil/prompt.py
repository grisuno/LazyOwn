"""Prompt and service projections for apt_distil experience priors."""

from __future__ import annotations

from typing import Any

from modules.apt_distil import ranker, store
from modules.apt_distil.fingerprint import scenario_fingerprint

MAX_BLOCK_CHARS = 1200
DEFAULT_LIMIT = 6


def _task_context(
    task_id: str, *, sessions_dir: Any = None, edr_profile: str = ""
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    try:
        from modules.lazy_loop import TaskStore

        record = TaskStore().get(str(task_id))
    except Exception:
        record = None
    fp = scenario_fingerprint(record, task_id=str(task_id), edr_profile=edr_profile, sessions_dir=sessions_dir)
    return fp, record


def rank_for_task(
    task_id: str,
    *,
    phase: str = "",
    action_kind: str = "",
    limit: int = DEFAULT_LIMIT,
    sessions_dir: Any = None,
    edr_profile: str = "",
) -> list[dict[str, Any]]:
    """Return ranked action priors for one task's current scenario."""
    fp, _record = _task_context(task_id, sessions_dir=sessions_dir, edr_profile=edr_profile)
    rows = store.action_stats(fp["scenario_key"], action_kind=action_kind, phase=phase)
    return ranker.rank_actions(rows, limit=limit)


def render_block(
    scenario_key: str,
    *,
    phase: str = "",
    action_kind: str = "",
    limit: int = DEFAULT_LIMIT,
    header: str = "Apt-distil experience (local prior, not ground truth)",
) -> str:
    """Render bounded proven and avoided actions for a scenario."""
    rows = store.action_stats(scenario_key, action_kind=action_kind, phase=phase)
    if not rows:
        return ""
    ranked = [row for row in ranker.rank_actions(rows, limit=limit) if int(row.get("successes", 0) or 0) > 0]
    avoided = sorted(
        rows,
        key=lambda row: (
            -(float(row.get("failures", 0) or 0) / max(1, int(row.get("attempts", 0) or 0))),
            -float(row.get("detection_rate", 0.0) or 0.0),
            str(row.get("action_id", "")),
        ),
    )
    avoided = [
        row for row in avoided if float(row.get("failures", 0) or 0) > 0 or float(row.get("detections", 0) or 0) > 0
    ][: max(1, limit)]
    lines = [f"{header} [{scenario_key}]:"]
    for row in ranked:
        lines.append(
            f"- proven {row['action_id']} ({row['successes']}/{row['attempts']}, "
            f"score {row['score']}, det {row['detection_rate']:.2f})"
        )
    for row in avoided:
        lines.append(
            f"- avoid {row['action_id']} ({row['successes']}/{row['attempts']}, "
            f"fail {row['failures']}, det {row['detection_rate']:.2f})"
        )
    return "\n".join(lines)[:MAX_BLOCK_CHARS]


def worker_block(task_id: str, *, limit: int = DEFAULT_LIMIT, phase: str = "") -> str:
    """Render the task-scenario prior block for the worker prompt."""
    fp, _record = _task_context(task_id)
    return render_block(
        fp["scenario_key"],
        phase=phase,
        action_kind="verb",
        limit=limit,
        header="Apt-distil experience for this scenario (local prior, not ground truth)",
    )


def scenario_block(task_id: str, *, limit: int = DEFAULT_LIMIT, phase: str = "") -> str:
    """Render the scenario prior block for the planner prompt.

    Args:
        task_id: Owning loop task id.
        limit: Maximum proven/avoided rows.
        phase: Optional phase filter.

    Returns:
        Bounded plain-text prior block, or empty when no scenario history.
    """
    fp, _record = _task_context(task_id)
    return render_block(
        fp["scenario_key"],
        phase=phase,
        action_kind="verb",
        limit=limit,
        header="Apt-distil scenario priors (local prior, not ground truth)",
    )


def summary(task_id: str = "", scenario_key: str = "") -> dict[str, Any]:
    """Return a JSON-ready experience summary for CLI/API surfaces."""
    if task_id and not scenario_key:
        fp, _record = _task_context(task_id)
        scenario_key = fp["scenario_key"]
    payload = store.scenario_summary(scenario_key)
    payload["ranked"] = ranker.rank_actions(payload.get("actions", []), limit=DEFAULT_LIMIT)
    return payload


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_BLOCK_CHARS",
    "rank_for_task",
    "render_block",
    "scenario_block",
    "summary",
    "worker_block",
]
