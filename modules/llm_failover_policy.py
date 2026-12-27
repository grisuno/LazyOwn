"""Shared local-first LLM failover policy.

The policy is an engagement guarantee, not a health heuristic:

* ``cloud`` keeps the historical behavior (local members first, then any
  configured cloud member when local is unavailable).
* ``deterministic`` never contacts a cloud member: only local backends
  remain eligible and an exhausted local chain returns empty so callers
  degrade to deterministic roles.
* ``none`` makes one local attempt with no failover at all.

Configuration lives in ``orchestrator.local_llm.failover`` (or
``local_only: true``, which implies ``deterministic``). Unknown values
fail closed to ``deterministic`` so a typo never silently enables cloud
leakage.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

CLOUD = "cloud"
DETERMINISTIC = "deterministic"
NONE = "none"
MODES = (CLOUD, DETERMINISTIC, NONE)
LOCAL_BACKENDS = frozenset({"llamacpp", "ollama", "pi"})


def _config(payload: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Resolve local-LLM settings, honoring an explicit payload override."""
    if isinstance(payload, Mapping):
        section = payload.get("orchestrator") if isinstance(payload.get("orchestrator"), Mapping) else {}
        local = section.get("local_llm") if isinstance(section, Mapping) else None
        return local if isinstance(local, Mapping) else {}
    try:
        from modules.orchestrator_config import local_llm_config

        return local_llm_config() or {}
    except Exception:
        return {}


def mode(payload: Mapping[str, Any] | None = None, *, override: str = "") -> str:
    """Return the normalized failover policy for this engagement."""
    raw = str(override or "").strip().lower()
    config = _config(payload)
    if not raw:
        raw = str(config.get("failover", "") or "").strip().lower()
    if raw in MODES:
        return raw
    if bool(config.get("local_only", False)):
        return DETERMINISTIC
    if raw:
        return DETERMINISTIC
    return CLOUD


def backend(model_spec: str) -> str:
    """Return the provider prefix of one model spec."""
    return str(model_spec or "").partition(":")[0].strip().lower()


def is_local(member: Any) -> bool:
    """Return True when a chain member uses a local backend."""
    if not isinstance(member, Mapping):
        return False
    return backend(str(member.get("model", "") or "")) in LOCAL_BACKENDS


def filter_chain(
    members: Iterable[Mapping[str, Any]],
    *,
    payload: Mapping[str, Any] | None = None,
    override: str = "",
) -> list[dict[str, Any]]:
    """Return the chain members allowed by the selected failover mode."""
    rows = [dict(member) for member in (members or ()) if isinstance(member, Mapping)]
    selected = mode(payload, override=override)
    if selected == CLOUD:
        return rows
    local = [member for member in rows if is_local(member)]
    if selected == NONE:
        return local[:1]
    return local


def allows_fallback(*, payload: Mapping[str, Any] | None = None, override: str = "") -> bool:
    """Return whether a failed member may be followed by another member."""
    return mode(payload, override=override) != NONE


__all__ = [
    "CLOUD",
    "DETERMINISTIC",
    "LOCAL_BACKENDS",
    "MODES",
    "NONE",
    "allows_fallback",
    "backend",
    "filter_chain",
    "is_local",
    "mode",
]
