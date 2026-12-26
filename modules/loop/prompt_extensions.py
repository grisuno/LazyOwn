"""Optional instruction blocks appended to loop prompt context.

Centralizes sensor priors, episodic memory recall, APT persona guidance and
the task brief so ``modules.lazy_loop`` stays within its refactor ratchet
ceiling while every feature remains independently gated and fail-soft.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def sensor_prior_block(task_id: str, graph: Any) -> str:
    """Return the sensor-priors prompt block when configured.

    Args:
        task_id: Loop task id.
        graph: Exploration graph for the task.

    Returns:
        Prompt block text, or an empty string when unavailable/disabled.
    """
    try:
        from modules import sensor_priors

        return sensor_priors.prompt_block(task_id, graph) or ""
    except Exception:
        return ""


def episode_block(task_id: str, graph: Any, record: Mapping[str, Any]) -> str:
    """Return the cross-campaign episode recall block when enabled.

    Args:
        task_id: Loop task id.
        graph: Exploration graph for the task.
        record: Task record mapping.

    Returns:
        Prompt block text, or an empty string when recall is off/unavailable.
    """
    try:
        from modules.loop import episode_memory

        settings = episode_memory._config()
        if not (settings.get("enabled", True) and settings.get("recall", True)):
            return ""
        return (
            episode_memory.prompt_block(
                task_id,
                graph,
                goal=str(record.get("goal", "") or ""),
                record=record,
            )
            or ""
        )
    except Exception:
        return ""


def persona_block(task_id: str, graph: Any, record: Mapping[str, Any], worker_view: bool) -> str:
    """Return the APT persona prompt block when the task declared one.

    Args:
        task_id: Loop task id.
        graph: Exploration graph for the task.
        record: Task record mapping.
        worker_view: Whether assembling the read-only worker view.

    Returns:
        Prompt block text, or an empty string when no persona applies.
    """
    try:
        from modules import apt_persona

        return apt_persona.prompt_block_for_task(task_id, record, graph=graph, worker_view=worker_view) or ""
    except Exception:
        return ""


def task_brief_block(task_id: str, graph: Any, assets: Any, store: Any) -> str:
    """Return the task brief prompt block when the task brief is enabled.

    Args:
        task_id: Loop task id.
        graph: Exploration graph for the task.
        assets: Global asset graph.
        store: Task store.

    Returns:
        Prompt block text, or an empty string when disabled/unavailable.
    """
    try:
        from modules import orchestrator_config
        from modules.loop import task_brief

        settings = orchestrator_config.loop_intel_config("task_brief")
        if not settings.get("enabled", True):
            return ""
        return (
            task_brief.render(
                task_brief.build(task_id, graph, assets, store),
                max_chars=int(settings.get("max_chars", 2200) or 2200),
            )
            or ""
        )
    except Exception:
        return ""


def extra_prompt_blocks(
    task_id: str,
    graph: Any,
    assets: Any,
    store: Any,
    record: Mapping[str, Any],
    worker_view: bool = False,
) -> list[str]:
    """Return the ordered optional prompt blocks that are non-empty.

    Args:
        task_id: Loop task id.
        graph: Exploration graph for the task.
        assets: Global asset graph.
        store: Task store.
        record: Task record mapping.
        worker_view: Whether assembling the read-only worker view.

    Returns:
        Ordered block strings (sensor priors, episodes, persona, task brief).
    """
    blocks = [sensor_prior_block(task_id, graph)]
    if not worker_view:
        blocks.append(episode_block(task_id, graph, record))
    blocks.append(persona_block(task_id, graph, record, worker_view))
    blocks.append(task_brief_block(task_id, graph, assets, store))
    return [block for block in blocks if block]


__all__ = [
    "episode_block",
    "extra_prompt_blocks",
    "persona_block",
    "sensor_prior_block",
    "task_brief_block",
]
