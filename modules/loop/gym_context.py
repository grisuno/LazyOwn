"""Active gym context resolution for autonomous loop launches.

Binds an unset ``config.lab`` to the unique active gym run whose target
matches the requested loop target, so prompt context, skill packs,
apt_distil fingerprints and auto epochs agree without an explicit
``--lab`` flag.
"""

from __future__ import annotations

from typing import Any


def apply_active_gym_context(config: Any, params: dict | None = None) -> dict:
    """Bind an unset lab field to the active gym that owns the target.

    Args:
        config: Parsed invocation with ``target`` and optional ``lab``.
        params: Payload mapping used to resolve scenario defaults.

    Returns:
        Mapping with ``gym_id`` and ``run_id`` when a gym was bound, else
        an empty mapping.
    """
    if str(getattr(config, "lab", "") or "").strip():
        return {}
    target = str(getattr(config, "target", "") or "").strip()
    if not target:
        return {}
    try:
        from modules import gym_registry

        run = gym_registry.active_run_for_target(target, payload=params)
    except Exception:
        return {}
    challenge_id = str(run.get("challenge_id", "") or "").strip()
    if not challenge_id:
        return {}
    config.lab = challenge_id
    from core.console import print_msg

    print_msg(
        f"[*] active gym detected: {challenge_id} (run {run.get('run_id', '')}) "
        f"on {target}; binding lab={challenge_id}"
    )
    return {"gym_id": challenge_id, "run_id": str(run.get("run_id", "") or "")}


__all__ = ["apply_active_gym_context"]
