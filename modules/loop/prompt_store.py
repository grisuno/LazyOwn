"""Operator overrides for harness prompts and wrap-up bodies.

Single persistence home for the Loop Console prompt editor. Only the
editable body is stored here; code-owned policy (artifact tail, disabled
tools, turn budget) still comes from the harness at render time, so an
override can never silence a guardrail.

Store layout (``sessions/lazy/prompt_overrides.json``)::

    {
      "prompts": {"planner": "..."},
      "writeups": {},
      "wrapups": {"worker|per_run": "..."},
      "bodies": {"worker_text_tool_header": "..."}
    }
"""

from __future__ import annotations

import threading
from typing import Any

from modules.loop.paths import load_json, save_json, store_path

AGENT_KEYS = ("goals", "planner", "worker", "mainagent", "reporter", "retester")
WRAPUP_FAMILIES = ("per_run", "task_timeout")
STORE_NAME = "prompt_overrides.json"

_LOCK = threading.Lock()


def _key(agent: str) -> str | None:
    """Return the canonical agent key or ``None`` when unknown."""
    value = str(agent or "").strip().lower()
    return value if value in AGENT_KEYS else None


def _family(family: str) -> str:
    """Return the canonical wrap-up family (default ``per_run``)."""
    value = str(family or "").strip().lower().replace("-", "_")
    return value if value in WRAPUP_FAMILIES else "per_run"


def _load() -> dict[str, Any]:
    """Load the override payload with both sections present."""
    try:
        raw = load_json(store_path(STORE_NAME), {"prompts": {}, "wrapups": {}, "bodies": {}})
    except (OSError, ValueError):
        raw = {"prompts": {}, "wrapups": {}, "bodies": {}}
    if not isinstance(raw, dict):
        raw = {}
    prompts = raw.get("prompts")
    wrapups = raw.get("wrapups")
    bodies = raw.get("bodies")
    raw["prompts"] = prompts if isinstance(prompts, dict) else {}
    raw["wrapups"] = wrapups if isinstance(wrapups, dict) else {}
    raw["bodies"] = bodies if isinstance(bodies, dict) else {}
    raw.pop("writeups", None)
    return raw


def _save(payload: dict[str, Any]) -> None:
    """Persist the override payload atomically, best effort."""
    with _LOCK:
        save_json(store_path(STORE_NAME), payload)


def overrides() -> dict[str, str]:
    """Return every prompt override keyed by agent lane."""
    return {str(k): str(v) for k, v in _load().get("prompts", {}).items()}


def _pack_body(agent: str) -> str:
    """Return a prompt-pack body for one lane (empty when none configured).

    Packs are the operator-authored markdown blocks managed by
    ``lazypack``: a block named ``loop-<agent>`` (for example
    ``loop-planner``) inside any configured target feeds the loop when no
    explicit override is stored. This is the single bridge between prompt
    packs and harness prompts; nothing else reads them.

    Args:
        agent: Canonical lane key.

    Returns:
        The first matching block body, or an empty string.
    """
    try:
        from pathlib import Path

        from modules.lazy_promptpacks import block_body
        from modules.orchestrator_config import prompt_packs_config

        name = f"loop-{agent}"
        for raw in prompt_packs_config().get("targets") or []:
            path = Path(str(raw)).expanduser()
            if not path.is_file():
                continue
            body = block_body(path.read_text(encoding="utf-8", errors="replace"), name)
            if body:
                return body
    except Exception:
        return ""
    return ""


def override(agent: str) -> str:
    """Return the stored body for one agent lane.

    Precedence: explicit stored override, then a ``loop-<agent>`` prompt
    pack block from the configured targets, then empty (harness default).
    """
    key = _key(agent)
    if key is None:
        return ""
    stored = str(_load().get("prompts", {}).get(key, "") or "")
    return stored or _pack_body(key)


def set_override(agent: str, text: str) -> dict:
    """Store one agent body override.

    Args:
        agent: Lane key (``goals``, ``planner``, ``worker``, ...).
        text: Prompt body; blank removes the override.

    Returns:
        ``{"agent", "text", "stored": bool}``.

    Raises:
        ValueError: Unknown lane key.
    """
    key = _key(agent)
    if key is None:
        raise ValueError(f"unknown agent lane: {agent!r}")
    body = str(text or "")
    payload = _load()
    if body.strip():
        payload["prompts"][key] = body
    else:
        payload["prompts"].pop(key, None)
    _save(payload)
    return {"agent": key, "text": body, "stored": bool(body.strip())}


def clear_override(agent: str) -> bool:
    """Remove one agent body override.

    Args:
        agent: Lane key.

    Returns:
        True when an override existed and was removed.
    """
    key = _key(agent)
    if key is None:
        return False
    payload = _load()
    existed = payload["prompts"].pop(key, None) is not None
    if existed:
        _save(payload)
    return existed


def wrapup_key(agent: str, family: str = "per_run") -> str:
    """Return the compound wrap-up store key ``agent|family``."""
    return f"{str(agent or '').strip().lower()}|{_family(family)}"


def wrapup_overrides() -> dict[str, str]:
    """Return every wrap-up override keyed by ``agent|family``."""
    return {str(k): str(v) for k, v in _load().get("wrapups", {}).items()}


def wrapup_override(agent: str, family: str = "per_run") -> str:
    """Return the stored wrap-up body for one lane/family (empty when unset)."""
    return str(_load().get("wrapups", {}).get(wrapup_key(agent, family), "") or "")


def set_wrapup(agent: str, family: str, text: str) -> dict:
    """Store one wrap-up body override.

    Args:
        agent: Lane key.
        family: ``per_run`` or ``task_timeout``.
        text: Prompt body; blank removes the override.

    Returns:
        ``{"agent", "family", "text", "stored"}``.
    """
    key = _key(agent) or str(agent or "").strip().lower()
    kind = _family(family)
    body = str(text or "")
    payload = _load()
    compound = f"{key}|{kind}"
    if body.strip():
        payload["wrapups"][compound] = body
    else:
        payload["wrapups"].pop(compound, None)
    _save(payload)
    return {"agent": key, "family": kind, "text": body, "stored": bool(body.strip())}


def clear_wrapup(agent: str, family: str) -> bool:
    """Remove one wrap-up override.

    Args:
        agent: Lane key.
        family: ``per_run`` or ``task_timeout``.

    Returns:
        True when an override existed and was removed.
    """
    payload = _load()
    existed = payload["wrapups"].pop(wrapup_key(agent, family), None) is not None
    if existed:
        _save(payload)
    return existed


def body_overrides() -> dict[str, str]:
    """Return every catalog prompt body override keyed by prompt id."""
    return {str(k): str(v) for k, v in _load().get("bodies", {}).items()}


def body_override(prompt_id: str) -> str:
    """Return the stored body for one prompt-catalog id (empty when unset)."""
    return str(_load().get("bodies", {}).get(str(prompt_id or "").strip(), "") or "")


def set_body(prompt_id: str, text: str) -> dict[str, Any]:
    """Store or clear one catalog prompt body override.

    Args:
        prompt_id: Stable prompt-catalog id.
        text: Prompt template body; blank removes the override.

    Returns:
        ``{"prompt_id", "text", "stored"}``.

    Raises:
        ValueError: The prompt id is empty.
    """
    key = str(prompt_id or "").strip()
    if not key:
        raise ValueError("prompt_id is required")
    body = str(text or "")
    payload = _load()
    if body.strip():
        payload["bodies"][key] = body
    else:
        payload["bodies"].pop(key, None)
    _save(payload)
    return {"prompt_id": key, "text": body, "stored": bool(body.strip())}


def clear_body(prompt_id: str) -> bool:
    """Remove one catalog prompt body override.

    Args:
        prompt_id: Stable prompt-catalog id.

    Returns:
        True when an override existed and was removed.
    """
    key = str(prompt_id or "").strip()
    payload = _load()
    existed = payload["bodies"].pop(key, None) is not None
    if existed:
        _save(payload)
    return existed


def snapshot() -> dict[str, Any]:
    """Return the whole override payload plus the editable lane catalogue."""
    payload = _load()
    return {
        "prompts": dict(payload.get("prompts", {})),
        "wrapups": dict(payload.get("wrapups", {})),
        "bodies": dict(payload.get("bodies", {})),
        "agents": list(AGENT_KEYS),
        "families": list(WRAPUP_FAMILIES),
    }


__all__ = [
    "AGENT_KEYS",
    "STORE_NAME",
    "WRAPUP_FAMILIES",
    "body_override",
    "body_overrides",
    "clear_body",
    "clear_override",
    "clear_wrapup",
    "override",
    "overrides",
    "set_body",
    "set_override",
    "set_wrapup",
    "snapshot",
    "wrapup_key",
    "wrapup_override",
    "wrapup_overrides",
]
