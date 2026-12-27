"""Unified diagnostic for why a loop task is not dispatching work.

Three independent brakes can keep a task quiet: admission/backpressure
(LLM queue or task cap), the campaign risk budget and the fact gate.
Reading the activity stream alone used to require archaeology; this
module resolves the current brake to one canonical reason and detail so
the engine can emit a single ``engine / pause_reason`` line.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _risk_budget_reason(task_id: str) -> dict[str, Any] | None:
    try:
        from modules.loop import risk_budget

        if risk_budget.blocks_dispatch(task_id):
            state = risk_budget.current(task_id)
            detail = (
                f"accumulated={state.get('accumulated')}/{state.get('limit')} "
                f"cumulative={state.get('cumulative')}/{state.get('campaign_limit')}"
            )
            return {"paused": True, "reason": "risk_budget", "detail": detail}
    except Exception:
        return None
    return None


def _backpressure_reason(payload: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    try:
        from modules.loop import swarm_backpressure

        verdict = swarm_backpressure.evaluate(payload=payload)
        if verdict.get("action") == "pause":
            return {
                "paused": True,
                "reason": "backpressure",
                "detail": str(verdict.get("reason", "") or "llm queue saturated")[:240],
            }
    except Exception:
        return None
    return None


def _fact_gate_reason(task_id: str) -> dict[str, Any] | None:
    try:
        from modules import lazy_loop as _host
        from modules.loop import swarm

        graph = _host.ExplorationGraph(task_id)
        pending = [node for node in graph.list("intent") if str(getattr(node, "state", "")) in ("pending", "open")]
        if not pending:
            return None
        blocked = swarm.eligible_intents(graph, include_blocked=True)
        if not blocked or any(row.get("eligible") for row in blocked):
            return None
        missing: list[str] = []
        for row in blocked:
            for item in row.get("missing", []) or []:
                if item not in missing:
                    missing.append(str(item))
        return {
            "paused": True,
            "reason": "fact_gate",
            "detail": f"open intents waiting for facts: {', '.join(missing[:8])}",
        }
    except Exception:
        return None


def current_pause(
    task_id: str,
    *,
    payload: Mapping[str, Any] | None = None,
    store: Any = None,
) -> dict[str, Any]:
    """Return the first active brake for a task or ``paused=False``.

    Args:
        task_id: Task/campaign identifier.
        payload: Optional payload override forwarded to backpressure.
        store: Optional TaskStore used to inspect the paused status.

    Returns:
        ``{"paused": bool, "reason": str, "detail": str}``.
    """
    if store is not None:
        try:
            record = store.get(task_id) or {}
            if str(record.get("status", "")) == "paused":
                return {"paused": True, "reason": "operator_pause", "detail": "task paused by operator"}
        except Exception:
            pass
    for check in (
        lambda: _risk_budget_reason(task_id),
        lambda: _backpressure_reason(payload),
        lambda: _fact_gate_reason(task_id),
    ):
        result = check()
        if result and result.get("paused"):
            return result
    return {"paused": False, "reason": "", "detail": ""}


__all__ = ["current_pause"]
