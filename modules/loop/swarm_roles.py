"""Heterogeneous swarm roles: per-role model floors and affinity bidding.

Roles are prompt/model perspectives over the existing ``LlmPool``. Each role
declares whether it calls an LLM at all and its minimum parameter floor in
billions, so a small verifier/mutator model is allowed where codegen or the
planner still require the larger main model. Member order comes from
affinity (provider conformance affinity plus ``verb_index`` BM25 verb
relevance) instead of blind round-robin.

Configuration precedence: profile defaults < payload
``orchestrator.swarm.roles.<role>`` / legacy ``loop_swarm_role_min_model_b``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

ROLE_PROFILES: dict[str, dict[str, Any]] = {
    "scout": {
        "llm": False,
        "min_model_b": 0.0,
        "lazy_role": "scout",
        "description": "Deterministic recon/enum worker; many parallel probes, no LLM calls.",
    },
    "codegen": {
        "llm": True,
        "min_model_b": 7.0,
        "lazy_role": "coder",
        "description": "Main model writes code-mode scripts and exploit mutations.",
    },
    "verifier": {
        "llm": True,
        "min_model_b": 3.0,
        "high_risk_min_model_b": 7.0,
        "lazy_role": "mirror",
        "description": "Small verifier checks evidence, retest verdicts and retells.",
    },
    "planner": {
        "llm": True,
        "min_model_b": 7.0,
        "lazy_role": "sage",
        "description": "Single-writer planner keeps the frontier and intents consistent.",
    },
    "mutator": {
        "llm": True,
        "min_model_b": 3.0,
        "lazy_role": "mender",
        "description": "Field-prior mutation proposals and repair hints.",
    },
}
_AGENT_ROLE = {
    "scout": "scout",
    "recon": "scout",
    "scout/recon": "scout",
    "codegen": "codegen",
    "coder": "codegen",
    "worker": "codegen",
    "exploit": "codegen",
    "mainagent": "codegen",
    "verifier": "verifier",
    "retester": "verifier",
    "verifier/retest": "verifier",
    "mirror": "verifier",
    "planner": "planner",
    "goals": "planner",
    "mutator": "mutator",
    "mender": "mutator",
}
CONFORMANCE_PATH = Path(__file__).resolve().parents[2] / "sessions" / "lazy" / "llm_conformance.json"
_SIZE_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:[.,]\d+)?)\s*b(?![A-Za-z0-9])", re.IGNORECASE)
_AFFINITY_TOP_VERBS = 12


def role_for_agent(agent: str) -> str:
    """Map an agent/lane label to one swarm role name."""
    text = str(agent or "").strip().lower()
    if text in _AGENT_ROLE:
        return _AGENT_ROLE[text]
    for prefix, role in _AGENT_ROLE.items():
        if text.startswith(prefix):
            return role
    return "verifier"


def role_profile(role: str) -> dict[str, Any]:
    """Return the normalized profile dict for one role name/alias."""
    name = role_for_agent(role)
    return {"name": name, **ROLE_PROFILES[name]}


def llm_role_roles() -> tuple[str, ...]:
    """Return every role that calls an LLM."""
    return tuple(name for name, spec in ROLE_PROFILES.items() if spec.get("llm"))


def _payload(payload: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    if isinstance(payload, Mapping):
        return payload
    try:
        from core.config import load_payload

        raw = load_payload() or {}
        return raw if isinstance(raw, Mapping) else {}
    except Exception:
        return {}


def min_model_b_for(role: str, payload: Mapping[str, Any] | None = None, *, high_risk: bool = False) -> float:
    """Return the minimum model size (billions of params) for one role.

    Args:
        role: Swarm role name or alias.
        payload: Optional payload mapping override.
        high_risk: Apply the role's high-risk floor (for example the
            verifier floor for destructive or credential-impact findings).
    """
    name = role_for_agent(role)
    value = float(ROLE_PROFILES[name].get("min_model_b", 0.0) or 0.0)
    data = _payload(payload)
    legacy_high = data.get("loop_swarm_role_high_risk_min_model_b")
    if high_risk and isinstance(legacy_high, Mapping) and legacy_high.get(name) is not None:
        try:
            value = max(value, float(legacy_high[name]))
        except (TypeError, ValueError):
            pass
    if high_risk:
        value = max(value, float(ROLE_PROFILES[name].get("high_risk_min_model_b", 0.0) or 0.0))
    overrides = data.get("loop_swarm_role_min_model_b")
    if isinstance(overrides, Mapping) and overrides.get(name) is not None:
        try:
            value = max(0.0, float(overrides[name]))
        except (TypeError, ValueError):
            pass
    swarm = data.get("orchestrator", {}).get("swarm") if isinstance(data.get("orchestrator"), Mapping) else None
    if isinstance(swarm, Mapping):
        roles = swarm.get("roles") if isinstance(swarm.get("roles"), Mapping) else {}
        spec = roles.get(name) if isinstance(roles, Mapping) else None
        if isinstance(spec, Mapping):
            if spec.get("min_model_b") is not None:
                try:
                    value = max(0.0, float(spec["min_model_b"]))
                except (TypeError, ValueError):
                    pass
            if high_risk and spec.get("high_risk_min_model_b") is not None:
                try:
                    value = max(value, float(spec["high_risk_min_model_b"]))
                except (TypeError, ValueError):
                    pass
    return round(value, 3)


def require_declared_size(payload: Mapping[str, Any] | None = None) -> bool:
    """Return whether unknown model sizes are rejected for strict swarm roles."""
    data = _payload(payload)
    section = data.get("orchestrator", {}).get("swarm") if isinstance(data.get("orchestrator"), Mapping) else None
    if not isinstance(section, Mapping):
        return False
    raw = section.get("require_size_b")
    if raw is None:
        return bool(section.get("enabled", False))
    return bool(raw)


_UNKNOWN_SIZE_POLICIES = frozenset({"allow", "infer", "deny"})
_UNKNOWN_SIZE_ALIASES = {"strict": "deny", "declared": "deny", "explicit": "deny"}


def unknown_size_policy(payload: Mapping[str, Any] | None = None) -> str:
    """Return how members with no explicit/parseable size are filtered.

    ``allow`` accepts unknown sizes for backward compatibility, ``infer``
    rejects unknown sizes but trusts a size token in the model name, and
    ``deny`` accepts only an explicit ``size_b``/``params_b`` profile field.
    Precedence mirrors the role floors: legacy flat key then
    ``orchestrator.swarm.unknown_size_policy``.
    """
    data = _payload(payload)
    section = data.get("orchestrator", {}).get("swarm") if isinstance(data.get("orchestrator"), Mapping) else None
    raw = data.get("loop_swarm_unknown_size_policy")
    if raw is None and isinstance(section, Mapping):
        raw = section.get("unknown_size_policy") or section.get("size_policy")
    if raw is not None:
        key = str(raw or "").strip().lower()
        key = _UNKNOWN_SIZE_ALIASES.get(key, key)
        if key in _UNKNOWN_SIZE_POLICIES:
            return key
    if isinstance(section, Mapping) and "require_size_b" in section and bool(section.get("require_size_b")):
        return "deny"
    if isinstance(section, Mapping) and bool(section.get("enabled", False)):
        return "infer"
    return "allow"


def member_size_source(member: Any) -> str:
    """Return whether a member size is ``declared``, ``inferred`` or ``unknown``."""
    if not isinstance(member, Mapping):
        return "unknown"
    for key in ("size_b", "params_b"):
        raw = member.get(key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return "declared"
    for key in ("model", "name", "hint"):
        text = str(member.get(key, "") or "")
        if text and _SIZE_RE.search(text):
            return "inferred"
    return "unknown"


def member_size_b(member: Any) -> float | None:
    """Return a member's parameter count in billions when declared."""
    if not isinstance(member, Mapping):
        return None
    for key in ("size_b", "params_b"):
        raw = member.get(key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return float(raw)
    for key in ("model", "name", "hint"):
        text = str(member.get(key, "") or "")
        if not text:
            continue
        match = _SIZE_RE.search(text)
        if match:
            try:
                return float(match.group(1).replace(",", "."))
            except ValueError:
                continue
    return None


def _conformance_affinity() -> dict[str, str]:
    """Return role -> member conformance affinity, fail-soft."""
    try:
        path = Path(CONFORMANCE_PATH)
        if not path.is_file():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    affinity = raw.get("affinity") if isinstance(raw, Mapping) else {}
    if not isinstance(affinity, Mapping):
        return {}
    mapped: dict[str, str] = {}
    for role_name, member in affinity.items():
        if str(member or "").strip():
            mapped[role_for_agent(str(role_name))] = str(member)
    return mapped


def _member_text(member: Mapping[str, Any]) -> str:
    """Return searchable affinity text for one chain member."""
    bits = [str(member.get("name", "") or ""), str(member.get("model", "") or "")]
    for key in ("skills", "tags", "tools", "verbs", "hint"):
        raw = member.get(key)
        if isinstance(raw, (list, tuple, set)):
            bits.extend(str(item) for item in raw)
        elif raw:
            bits.append(str(raw))
    return " ".join(bits).lower()


@lru_cache(maxsize=128)
def _verb_matches(intent_text: str, role: str) -> tuple[str, ...]:
    """Return top verb names for the role/intent wording via verb_index."""
    query = f"{role} {str(intent_text or '')}".strip()
    if not query:
        return []
    try:
        from modules.loop import verb_index

        rows = verb_index.search(query, limit=_AFFINITY_TOP_VERBS, enabled_only=False)
    except Exception:
        return ()
    return tuple(str(row.get("verb", "") or "").lower() for row in rows if row.get("verb"))


def affinity_score(
    member: Mapping[str, Any],
    role: str,
    *,
    intent_text: str = "",
    conformance: Mapping[str, str] | None = None,
) -> float:
    """Score one member's affinity to one role/intent."""
    name = role_for_agent(role)
    affinity = conformance if conformance is not None else _conformance_affinity()
    text = _member_text(member)
    score = 0.0
    preferred = str(affinity.get(name, "") or "")
    if preferred and preferred == str(member.get("name", "") or ""):
        score += 5.0
    verbs = _verb_matches(intent_text, name)
    matched = 0
    for verb in verbs:
        if verb and verb in text:
            score += 2.0
            matched += 1
            if matched >= 3:
                break
    tokens = {tok for tok in re.findall(r"[a-z0-9_]{3,}", str(intent_text or "").lower())}
    if tokens:
        overlap = sum(1 for token in tokens if token in text)
        score += min(1.5, 0.25 * overlap)
    return round(score, 4)


def order_for_role(
    members: Iterable[Mapping[str, Any]],
    role: str,
    *,
    intent_text: str = "",
    task_id: str = "",
    payload: Mapping[str, Any] | None = None,
    high_risk: bool = False,
) -> list[dict[str, Any]]:
    """Filter members by the role floor and order them by affinity.

    Args:
        members: Chain members (name/model/priority mappings).
        role: Swarm role name or agent alias.
        intent_text: Intent wording used for verb BM25 affinity.
        task_id: Owning task id (kept for session affinity parity).
        payload: Optional payload mapping override.
        high_risk: Apply the role's high-risk floor for sensitive verdicts.

    Returns:
        New ordered list; empty for non-LLM roles or when no member clears
        the role floor.
    """
    del task_id
    name = role_for_agent(role)
    if not ROLE_PROFILES[name].get("llm", True):
        return []
    floor = min_model_b_for(name, payload, high_risk=high_risk)
    strict_size = require_declared_size(payload)
    policy = unknown_size_policy(payload)
    rows = [dict(member) for member in (members or []) if isinstance(member, Mapping)]
    eligible: list[dict[str, Any]] = []
    for member in rows:
        size = member_size_b(member)
        source = member_size_source(member)
        if floor > 0:
            if policy == "deny" and source != "declared":
                continue
            if policy == "infer" and size is None:
                continue
            if size is None and strict_size and policy == "infer":
                continue
        if size is not None and size < floor:
            continue
        eligible.append(member)
    conformance = _conformance_affinity()

    def _priority(member: Mapping[str, Any]) -> float:
        try:
            return float(member.get("priority", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    eligible.sort(
        key=lambda member: (
            0 if str(member.get("model", "") or "").partition(":")[0].strip().lower() == "llamacpp" else 1,
            -affinity_score(member, name, intent_text=intent_text, conformance=conformance),
            -_priority(member),
            str(member.get("name", "")),
        )
    )
    return eligible


def prompt_role(role: str) -> str:
    """Return the matching ``modules.lazy_roles`` prompt role name."""
    return str(ROLE_PROFILES[role_for_agent(role)].get("lazy_role", "sage"))


__all__ = [
    "CONFORMANCE_PATH",
    "ROLE_PROFILES",
    "affinity_score",
    "llm_role_roles",
    "member_size_b",
    "member_size_source",
    "require_declared_size",
    "unknown_size_policy",
    "min_model_b_for",
    "order_for_role",
    "prompt_role",
    "role_for_agent",
    "role_profile",
]
