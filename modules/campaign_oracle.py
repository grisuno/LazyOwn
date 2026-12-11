"""Bounded oracle-weight summary for the campaign timeline drawer.

The autonomous loop ranks its next action with a Q-table persisted under
``sessions/expert_qvalues.json`` and an exploration rate in
``sessions/rl_epsilon.json``. Operators need those numbers next to the
decision they produced, but the raw table is large and free-form. This
module is the single shaping contract: numeric weights only, ranked, capped
and JSON-ready. It never reads files (the C2 owns confinement) and never
raises on malformed input.

Design contract:
    - Pure: mapping in, plain dict out.
    - Bounded: contexts, actions and key lengths are capped.
    - Type-safe: non-numeric entries (for example ``"prior"``) are dropped.
"""

from __future__ import annotations

from typing import Any

MAX_CONTEXTS = 20
MAX_ACTIONS = 10
MAX_KEY_CHARS = 120


def _as_weight(value: Any) -> float | None:
    """Return a finite numeric weight, or None for non-numeric values.

    Args:
        value: Raw Q-table cell.

    Returns:
        The float weight, or None for booleans, text labels and garbage.
    """
    if isinstance(value, bool):
        return None
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return None
    if weight != weight or weight in (float("inf"), float("-inf")):
        return None
    return weight


def summarize(
    qvalues: Any,
    epsilon: Any = None,
    *,
    max_contexts: int = MAX_CONTEXTS,
    max_actions: int = MAX_ACTIONS,
) -> dict[str, Any]:
    """Shape the raw Q-table into a ranked, bounded summary.

    Args:
        qvalues: Parsed ``expert_qvalues.json`` mapping of context to
            action weights.
        epsilon: Exploration rate from ``rl_epsilon.json`` (mapping or
            scalar).
        max_contexts: Context cap.
        max_actions: Actions kept per context.

    Returns:
        ``{"epsilon": float | None, "contexts": [{"context", "actions"}]}``
        with actions as ``[name, weight]`` pairs, heaviest first.
    """
    raw_epsilon = epsilon.get("epsilon") if isinstance(epsilon, dict) else epsilon
    contexts: list[dict[str, Any]] = []
    if isinstance(qvalues, dict):
        for context, actions in qvalues.items():
            if not isinstance(actions, dict):
                continue
            ranked = [
                (str(action)[:MAX_KEY_CHARS], weight)
                for action, value in actions.items()
                if (weight := _as_weight(value)) is not None
            ]
            if not ranked:
                continue
            ranked.sort(key=lambda item: (-item[1], item[0]))
            contexts.append(
                {
                    "context": str(context)[:MAX_KEY_CHARS],
                    "actions": [[action, round(weight, 4)] for action, weight in ranked[: max(1, int(max_actions))]],
                }
            )
            if len(contexts) >= max(1, int(max_contexts)):
                break
    contexts.sort(key=lambda row: row["context"])
    return {"epsilon": _as_weight(raw_epsilon), "contexts": contexts}


__all__ = ["MAX_ACTIONS", "MAX_CONTEXTS", "summarize"]
