"""Swarm backpressure: shed LLM work to deterministic roles or pause admission.

The controller reads the local llama.cpp server ``/slots`` snapshot when
available and the in-process scheduler stats (inflight/waiting/slots). When
the model queue grows it degrades swarm workers to deterministic roles
(``scout``) or pauses new task admission, so the loop never stampedes a
fixed ``-np`` slot budget. Flag-gated by ``orchestrator.swarm.enabled``
(default false); every probe is bounded and fail-soft.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from typing import Any

DETERMINISTIC_WAITING = 2
PAUSE_WAITING = 6
SERVER_PROBE_TIMEOUT_SEC = 0.4
SERVER_PROBE_TTL_SEC = 5.0
DETERMINISTIC_ROLE = "scout"

_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _config(payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return merged backpressure settings (conservative defaults)."""
    data = payload
    if data is None:
        try:
            from core.config import load_payload

            data = load_payload() or {}
        except Exception:
            data = {}
    section = {}
    if isinstance(data, Mapping):
        swarm = data.get("orchestrator", {}).get("swarm") if isinstance(data.get("orchestrator"), Mapping) else None
        if isinstance(swarm, Mapping) and isinstance(swarm.get("backpressure"), Mapping):
            section = dict(swarm["backpressure"])
    out = {
        "enabled": True,
        "deterministic_waiting": DETERMINISTIC_WAITING,
        "pause_waiting": PAUSE_WAITING,
    }
    out.update(section)
    out["enabled"] = bool(out.get("enabled", True))
    for key, floor in (("deterministic_waiting", 1), ("pause_waiting", 2)):
        try:
            out[key] = max(floor, int(out.get(key, floor) or floor))
        except (TypeError, ValueError):
            out[key] = DETERMINISTIC_WAITING if key == "deterministic_waiting" else PAUSE_WAITING
    if out["pause_waiting"] < out["deterministic_waiting"]:
        out["pause_waiting"] = out["deterministic_waiting"]
    return out


def reset_cache() -> None:
    """Clear the server slot probe cache (tests)."""
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


def server_slot_snapshot(payload: Mapping[str, Any] | None = None, *, now: float | None = None) -> dict[str, Any]:
    """Return ``{slots, busy, source}`` from the local llama.cpp ``/slots``.

    Fail-soft: an unreachable server yields an empty mapping.
    """
    try:
        from modules.loop import llm_pool

        base = llm_pool._slot_base_url({})
        stamp = float(now if now is not None else time.time())
        with _PROBE_LOCK:
            cached = _PROBE_CACHE.get(base)
            if cached is not None and stamp - cached[0] < SERVER_PROBE_TTL_SEC:
                return dict(cached[1])
        data = llm_pool._http_json(f"{base}/slots", SERVER_PROBE_TIMEOUT_SEC)
        if not isinstance(data, list):
            return {}
        busy = sum(1 for item in data if isinstance(item, Mapping) and bool(item.get("is_processing")))
        snapshot = {"slots": len(data), "busy": busy, "source": "server-slots"}
        with _PROBE_LOCK:
            _PROBE_CACHE[base] = (stamp, snapshot)
        return dict(snapshot)
    except Exception:
        return {}


def evaluate(
    stats: Mapping[str, Any] | None = None,
    *,
    payload: Mapping[str, Any] | None = None,
    server: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Evaluate queue pressure and return the backpressure action.

    Returns:
        ``{action: normal|deterministic|pause, reason, waiting, inflight,
        slots, busy, load, source}``.
    """
    try:
        from modules.loop import swarm

        if not swarm.enabled(payload):
            return {"action": "normal", "reason": "swarm disabled", "waiting": 0, "inflight": 0, "slots": 0}
    except Exception:
        return {"action": "normal", "reason": "unavailable", "waiting": 0, "inflight": 0, "slots": 0}
    cfg = _config(payload)
    if not cfg.get("enabled", True):
        return {"action": "normal", "reason": "backpressure disabled", "waiting": 0, "inflight": 0, "slots": 0}
    if stats is None:
        try:
            from modules.loop import llm_scheduler

            stats = llm_scheduler.shared_scheduler().stats()
        except Exception:
            stats = {}
    waiting = int((stats or {}).get("waiting", 0) or 0)
    inflight = int((stats or {}).get("inflight", 0) or 0)
    slots = int((stats or {}).get("slots", 0) or 0)
    snap = dict(server) if isinstance(server, Mapping) and server else server_slot_snapshot(payload, now=now)
    busy = int(snap.get("busy", 0) or 0)
    if int(snap.get("slots", 0) or 0) > 0:
        slots = max(slots, int(snap.get("slots", 0) or 0)) if slots else int(snap.get("slots", 0) or 0)
    saturated = bool(snap) and int(snap.get("slots", 0) or 0) > 0 and busy >= int(snap.get("slots", 0) or 0)
    action = "normal"
    reason = "queue healthy"
    if waiting >= int(cfg["pause_waiting"]):
        action = "pause"
        reason = f"llm queue waiting={waiting} >= pause threshold {cfg['pause_waiting']}"
    elif waiting >= int(cfg["deterministic_waiting"]) or saturated:
        action = "deterministic"
        reason = (
            f"llm queue waiting={waiting} >= deterministic threshold {cfg['deterministic_waiting']}"
            if waiting >= int(cfg["deterministic_waiting"])
            else f"llama.cpp slots saturated ({busy}/{snap.get('slots', 0)})"
        )
    return {
        "action": action,
        "reason": reason,
        "waiting": waiting,
        "inflight": inflight,
        "slots": slots,
        "busy": busy,
        "source": str(snap.get("source", "") or "scheduler"),
    }


def worker_role(role: str, *, payload: Mapping[str, Any] | None = None, verdict: Mapping[str, Any] | None = None) -> str:
    """Return the effective role after backpressure downgrade."""
    result = verdict if isinstance(verdict, Mapping) else evaluate(payload=payload)
    if result.get("action") == "deterministic":
        return DETERMINISTIC_ROLE
    return str(role or "")


def llm_allowed(*, payload: Mapping[str, Any] | None = None, verdict: Mapping[str, Any] | None = None) -> bool:
    """Return False when swarm backpressure parks LLM calls this round."""
    result = verdict if isinstance(verdict, Mapping) else evaluate(payload=payload)
    return str(result.get("action", "normal")) == "normal"


def admission_paused(*, payload: Mapping[str, Any] | None = None, verdict: Mapping[str, Any] | None = None) -> bool:
    """Return True when new task admission should pause for backpressure."""
    result = verdict if isinstance(verdict, Mapping) else evaluate(payload=payload)
    return str(result.get("action", "normal")) == "pause"


__all__ = [
    "DETERMINISTIC_WAITING",
    "PAUSE_WAITING",
    "admission_paused",
    "evaluate",
    "llm_allowed",
    "reset_cache",
    "server_slot_snapshot",
    "worker_role",
]
