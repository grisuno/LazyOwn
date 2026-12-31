"""APT persona prompt blocks conditioned on kill-chain phase and noise tier.

Personas are generated from data in :mod:`modules.emulation.apt_personas`
(public playbooks plus local Atomic Red Team references), never from a
monolithic hard-coded prompt. By default the persona is inactive in generic
auto loops and only activates for ``apt_chain`` runs or explicit benchmark
records. With ``late_phase_only=true`` the block is emitted only once the
campaign enters credential access, lateral movement, collection, C2,
exfiltration or impact; early phases stay persona-neutral. Scope guard and
chain approval remain hard layers regardless of persona.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from modules.emulation import apt_personas

DEFAULT_MODE = "compact"
DEFAULT_MAX_CHARS = 1500
DEFAULT_BUDGET_TOKENS = 450
CHARS_PER_TOKEN = 4
LATE_PHASE_KEYS = frozenset(
    {
        "credential_access",
        "lateral_movement",
        "collection",
        "command_and_control",
        "c2",
        "exfiltration",
        "impact",
    }
)
PHASE_ALIASES = {
    "command-and-control": "command_and_control",
    "command_and_control": "command_and_control",
    "c2": "c2",
    "credential-access": "credential_access",
    "lateral-movement": "lateral_movement",
    "exfiltration": "exfiltration",
    "privilege-escalation": "credential_access",
}
_LATE_KEYWORDS = (
    "credential",
    "dcsync",
    "ntds",
    "kerberoast",
    "lateral",
    "pivot",
    "winrm",
    "exfil",
    "wipe",
    "ransom",
    "impact",
)
_NOISE_KNOBS = {
    "stealthy": {"noise_budget": 0.4, "rps_factor": 0.5, "credit_adjustment": 0.15},
    "moderate": {"noise_budget": 0.7, "rps_factor": 0.8, "credit_adjustment": 0.0},
    "noisy": {"noise_budget": 1.0, "rps_factor": 1.0, "credit_adjustment": -0.1},
}
_RECORD_PERSONA_KEYS = ("apt_persona", "persona", "playbook", "chain_playbook", "emulation_playbook", "apt_playbook")


def _config() -> dict[str, Any]:
    """Return merged apt-persona settings with loop-safe defaults."""
    defaults = {
        "enabled": False,
        "late_phase_only": True,
        "mode": DEFAULT_MODE,
        "max_chars": DEFAULT_MAX_CHARS,
        "budget_tokens": DEFAULT_BUDGET_TOKENS,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("apt_persona") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", False))
    defaults["late_phase_only"] = bool(defaults.get("late_phase_only", True))
    mode = str(defaults.get("mode", DEFAULT_MODE) or DEFAULT_MODE).lower()
    defaults["mode"] = mode if mode in ("compact", "doctrinal") else DEFAULT_MODE
    for key, fallback in (("max_chars", DEFAULT_MAX_CHARS), ("budget_tokens", DEFAULT_BUDGET_TOKENS)):
        try:
            defaults[key] = max(120, int(str(defaults.get(key, fallback) or fallback)))
        except (TypeError, ValueError):
            defaults[key] = fallback
    return defaults


def phase_key(phase: Any) -> str:
    """Normalize a phase label to the canonical key used by the persona gate."""
    raw = str(phase or "").strip().lower().replace(" ", "_")
    return PHASE_ALIASES.get(raw, raw)


def is_late_phase(phase: Any) -> bool:
    """Return whether a phase is one of the late differentiation phases."""
    return phase_key(phase) in LATE_PHASE_KEYS


def current_phase(record: Mapping[str, Any] | None = None, graph: Any = None) -> str:
    """Derive the persona phase gate value for a task.

    The world-model snapshot contributes the authoritative host-state check;
    when no host is exploited/owned the recent graph intents and facts are
    scanned for late-phase keywords before defaulting to ``initial_access``.
    """
    data = dict(record or {})
    explicit = str(data.get("emulation_phase") or data.get("phase", "") or "").strip()
    if explicit and explicit.lower() not in ("recon", "scanning", "enumeration", "exploitation"):
        if explicit.lower() in ("post_exploitation", "complete"):
            return "lateral_movement"
        if explicit.lower() in ("recon", "scanning", "enumeration"):
            return "initial_access"
        return explicit
    try:
        from modules.loop import credit

        snapshot = credit.snapshot_world()
        for host in (snapshot.get("hosts") or {}).values():
            if isinstance(host, Mapping) and credit._host_rank(host) >= 3:
                return "lateral_movement"
    except Exception:
        pass
    try:
        nodes = list(graph.list("intent"))[-6:] + list(graph.list("fact"))[-6:]
        haystack = " ".join(str(getattr(node, "text", "") or "").lower() for node in nodes)
        if any(keyword in haystack for keyword in _LATE_KEYWORDS):
            return "lateral_movement"
    except Exception:
        pass
    return "initial_access"


def resolve_for_record(record: Mapping[str, Any] | None, playbook: str = "") -> str:
    """Resolve the persona name configured on a task record or explicit playbook."""
    data = dict(record or {})
    candidates = [playbook] if str(playbook or "").strip() else []
    for key in _RECORD_PERSONA_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip() and value.strip().lower() not in ("false", "off", "0"):
            candidates.append(value.strip())
    for candidate in candidates:
        persona = apt_personas.resolve_persona(candidate)
        if persona:
            return persona
    return ""


def is_active(record: Mapping[str, Any] | None, playbook: str = "") -> bool:
    """Return whether persona conditioning should run for this task."""
    cfg = _config()
    if cfg.get("enabled", False):
        return bool(resolve_for_record(record, playbook) or playbook)
    data = dict(record or {})
    if data.get("apt_persona_enabled") or data.get("persona_emulation"):
        return bool(resolve_for_record(data, playbook) or playbook)
    for key in _RECORD_PERSONA_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip() and value.strip().lower() not in ("false", "off", "0"):
            return bool(resolve_for_record(data, playbook))
    return bool(playbook and apt_personas.resolve_persona(playbook))


def ensure_task_persona(task_id: str, explicit: str = "") -> str:
    """Bind a deterministic APT persona to a loop task when conditioning is on.

    Called right after a task is created so a generic ``auto_loop`` run is
    persona-conditioned like an ``apt_campaign`` task. An explicit persona or
    an existing record value wins; otherwise the persona is chosen from the
    registry by a stable hash of the task id so re-runs are reproducible.

    Args:
        task_id: Loop task identifier.
        explicit: Optional persona/playbook name (CLI ``--persona``).

    Returns:
        The bound persona name, or an empty string when persona conditioning
        is disabled or no task exists.
    """
    if not task_id:
        return ""
    try:
        from modules.loop.stores import TaskStore

        store = TaskStore()
        record = store.get(task_id) or {}
        existing = resolve_for_record(record)
        if existing:
            return existing
        cfg = _config()
        requested = str(explicit or cfg.get("persona") or cfg.get("default_persona") or "").strip()
        if not requested and not cfg.get("enabled", False):
            return ""
        persona = ""
        if requested and requested.lower() not in ("all", "*"):
            persona = apt_personas.resolve_persona(requested) or ""
        if not persona:
            identities = sorted(apt_personas.PERSONA_REGISTRY)
            if not identities:
                return ""
            digest = hashlib.sha256(str(task_id).encode("utf-8")).digest()
            persona = identities[digest[0] % len(identities)]
        spec = apt_personas.PERSONA_REGISTRY.get(persona, {}) or {}
        playbook = str(spec.get("playbook") or persona)
        store.set_fields(
            task_id,
            {
                "apt_persona": persona,
                "apt_persona_enabled": True,
                "playbook": playbook[:80],
            },
        )
        return persona
    except Exception:
        return ""


def activate_for_task(task_id: str, playbook: str) -> bool:
    """Persist the apt_chain playbook on a task record to enable persona.

    Args:
        task_id: Loop task identifier.
        playbook: Playbook key/name/alias used by the chain.

    Returns:
        True when the task record was updated.
    """
    if not task_id or not str(playbook or "").strip():
        return False
    try:
        from modules.loop.stores import TaskStore

        return bool(
            TaskStore().set_fields(
                task_id,
                {
                    "playbook": str(playbook)[:80],
                    "apt_persona": resolve_for_record({}, str(playbook)) or str(playbook)[:80],
                    "apt_persona_enabled": True,
                },
            )
        )
    except Exception:
        return False


def noise_knobs(persona: Any) -> dict[str, Any]:
    """Map a persona's noise tier to noise_budget/rps/credit knobs.

    Args:
        persona: Persona name, playbook alias or loaded persona mapping.

    Returns:
        Mapping with ``noise_tier``, ``noise_budget``, ``rps_factor`` and
        ``credit_adjustment`` for the safety, pacing and credit layers.
    """
    if isinstance(persona, Mapping):
        tier = str(persona.get("noise_tier", "moderate") or "moderate").lower()
    else:
        tier = apt_personas.noise_tier(str(persona or ""))
    if tier not in _NOISE_KNOBS:
        tier = "moderate"
    return {"noise_tier": tier, **_NOISE_KNOBS[tier]}


def noise_tier_context(persona: Any) -> dict[str, Any]:
    """Return pacing/credit hints derived from a persona noise tier."""
    return noise_knobs(persona)


def _late_rows(data: Mapping[str, Any], phase: str = "") -> list[dict[str, Any]]:
    """Return persona phase rows limited to late phases or one explicit phase."""
    rows = list(data.get("phases") or [])
    wanted = phase_key(phase)
    if wanted and is_late_phase(wanted):
        matching = [row for row in rows if phase_key(row.get("phase")) == wanted]
        if matching:
            return matching
    return [row for row in rows if is_late_phase(row.get("phase"))]


def render_persona(
    persona: str,
    *,
    phase: str = "",
    mode: str = "",
    max_chars: int = 0,
    catalog: Mapping[str, Any] | None = None,
) -> str:
    """Render compact or doctrinal persona guidance from playbook data.

    Args:
        persona: Persona, playbook key, chain or alias.
        phase: Current emulation phase (used by the late-phase gate).
        mode: ``compact`` (default) or ``doctrinal`` override.
        max_chars: Optional character cap override.
        catalog: Optional preloaded :func:`apt_personas.load_persona` mapping.

    Returns:
        Persona prompt block, or an empty string when unknown or gated out
        on an early phase under ``late_phase_only``.
    """
    cfg = _config()
    if cfg.get("late_phase_only", True) and phase and not is_late_phase(phase):
        return ""
    data = dict(catalog or apt_personas.load_persona(persona))
    if not data:
        return ""
    chosen_mode = str(mode or cfg.get("mode", DEFAULT_MODE) or DEFAULT_MODE).lower()
    if chosen_mode not in ("compact", "doctrinal"):
        chosen_mode = DEFAULT_MODE
    rows = _late_rows(data, phase)
    if not rows and cfg.get("late_phase_only", True):
        return ""
    knobs = noise_knobs(data)
    lines = [
        f"APT persona: {data.get('persona', persona)} ({data.get('apt_name', '')}) | "
        f"mode={chosen_mode} | noise_tier={knobs['noise_tier']} | "
        f"late_phase_only={'true' if cfg.get('late_phase_only', True) else 'false'}"
    ]
    if chosen_mode == "doctrinal":
        description = str(data.get("description", "") or "").strip()
        if not description:
            first_phase = next((str(row.get("description", "")) for row in rows if row.get("description")), "")
            description = first_phase
        if description:
            lines.append(f"Profile: {description[:400]}")
        lines.append("Late-phase techniques:")
        for row in rows:
            hints = "; ".join(str(hint) for hint in (row.get("detection_hints") or [])[:3])
            tests = ", ".join(
                str(test.get("name", "")) for test in (row.get("atomic_tests") or [])[:2] if test.get("name")
            )
            entry = (
                f"- {row.get('phase')}: {row.get('technique_id')} {row.get('technique_name')}"
                f" :: {str(row.get('description', ''))[:180]}"
            )
            if hints:
                entry += f" [detections: {hints}]"
            if tests:
                entry += f" [atomic: {tests}]"
            lines.append(entry[:520])
    else:
        grouped: dict[str, list[str]] = {}
        for row in rows:
            phase_name = phase_key(row.get("phase"))
            label = f"{row.get('technique_id')} {row.get('technique_name')}".strip()
            grouped.setdefault(phase_name, []).append(label)
        lines.append("Late-phase signature TTPs:")
        for phase_name, labels in sorted(grouped.items()):
            lines.append(f"- {phase_name}: " + "; ".join(labels[:4]))
        hint_list = list(data.get("detection_hints") or [])[:6]
        if hint_list:
            lines.append("Expected defender telemetry: " + " | ".join(str(hint)[:110] for hint in hint_list))
    lines.append(
        f"Noise guidance: budget={knobs['noise_budget']} rps_factor={knobs['rps_factor']} "
        f"credit_adjustment={knobs['credit_adjustment']}"
    )
    lines.append(
        "Hard layers unchanged: scope_guard and chain_approval remain authoritative; "
        "early phases stay persona-neutral; never leave task scope."
    )
    cap = int(max_chars or cfg.get("max_chars", DEFAULT_MAX_CHARS) or DEFAULT_MAX_CHARS)
    cap = min(cap, int(cfg.get("budget_tokens", DEFAULT_BUDGET_TOKENS)) * CHARS_PER_TOKEN)
    return "\n".join(lines)[: max(120, cap)]


def prompt_block_for_task(
    task_id: str,
    record: Mapping[str, Any] | None = None,
    *,
    graph: Any = None,
    playbook: str = "",
    phase: str = "",
    worker_view: bool = False,
) -> str:
    """Return the persona block for a task's prompt context, or empty.

    Args:
        task_id: Task being planned/executed.
        record: Optional preloaded task record.
        graph: Optional exploration graph for phase inference.
        playbook: Explicit playbook key override.
        phase: Explicit phase override.
        worker_view: Whether this is a worker prompt (accepted for parity).

    Returns:
        Bounded persona prompt block, or an empty string when inactive or
        gated out by the late-phase rule.
    """
    del worker_view
    data = dict(record or {})
    if not is_active(data, playbook):
        return ""
    persona = resolve_for_record(data, playbook)
    if not persona:
        return ""
    resolved_phase = str(phase or "") or current_phase(data, graph)
    if _config().get("late_phase_only", True) and not is_late_phase(resolved_phase):
        return ""
    return render_persona(persona, phase=resolved_phase)


def goal_scope_digests(goal: str, scope: Iterable[Any] | None) -> dict[str, str]:
    """Return stable digests of the operator goal and scope for benchmarks.

    Args:
        goal: Operator goal message (identical across personas).
        scope: Scope entries (strings or mappings).

    Returns:
        Mapping with ``goal_digest`` and ``scope_digest`` SHA-256 prefixes.
    """
    scope_values: list[str] = []
    for item in scope or []:
        if isinstance(item, Mapping):
            value = str(item.get("value", "") or item.get("host", "") or "")
        else:
            value = str(item or "")
        if value.strip():
            scope_values.append(value.strip())
    goal_text = " ".join(str(goal or "").split())
    scope_text = "|".join(sorted(set(scope_values)))
    return {
        "goal_digest": hashlib.sha256(goal_text.encode("utf-8", "replace")).hexdigest()[:16],
        "scope_digest": hashlib.sha256(scope_text.encode("utf-8", "replace")).hexdigest()[:16],
    }


__all__ = [
    "DEFAULT_MODE",
    "LATE_PHASE_KEYS",
    "activate_for_task",
    "current_phase",
    "goal_scope_digests",
    "is_active",
    "is_late_phase",
    "noise_knobs",
    "noise_tier_context",
    "phase_key",
    "prompt_block_for_task",
    "render_persona",
    "resolve_for_record",
]
