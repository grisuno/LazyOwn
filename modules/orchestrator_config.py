"""Operator configuration for the loop core: profiles, stages and auto verbs.

YAML is the default source of truth. ``config/orchestrator.yaml`` declares
profiles, pipeline stages, numeric limits, budgets, default chain/playbook
and outcome sink toggles. ``payload.json`` keeps runtime overrides under
``orchestrator``; an override always wins over YAML.

The module exposes one merged view so the TUI, the runner and the engine
read the same values. A missing or invalid YAML never stops the loop: the
built-in fallback table keeps it running.
"""

from __future__ import annotations

import contextlib
import copy
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

log = logging.getLogger("orchestrator_config")

BASE_DIR = Path(__file__).resolve().parent.parent
ORCHESTRATOR_YAML_PATH = BASE_DIR / "config" / "orchestrator.yaml"
_MAX_YAML_BYTES = 200_000

STAGE_DEFS = (
    ("enrich", "Asset enrichment (DNS/HTTP)", "every round: first untested scoped assets, 300s cooldown per asset"),
    ("scheduler", "TriggerStore / scheduler due()", "every round: interval, service, task_create, timeout events"),
    (
        "cron",
        "Campaign cron tick (SQLite scheduled commands, chains and tasks)",
        "every round before the scheduler, due jobs claimed atomically",
    ),
    ("planner", "Planner wake (heuristics + LLM)", "every round unless paused, expired or over budget"),
    ("workers", "Frontier claim + worker execution", "every round while open intents exist (up to --workers)"),
    ("traffic_ingest", "Recorder proxy ingest", "every round while proxy autostart is enabled"),
    ("retest", "Auto retest pending findings", "every round, up to 3 findings per round"),
    ("reporter", "Apply background reporter drafts", "every round when a finished draft is ready"),
    ("compact", "Cold-graph compaction round stamps", "every planner round; triggers by thresholds and cooldown"),
    ("intel_sync", "Fuse into world model / objectives", "throttled 15s per round; forced on terminal status"),
    ("wrapup", "Final planner round + settlement summary", "on exhausted or timeout status"),
    ("archive", "Task and traffic archive snapshot", "on terminal status (done, exhausted, timeout)"),
    ("report", "Findings report export", "on terminal status when findings exist"),
    ("notify", "Channel notifications (finding, task_status)", "on finding creation and terminal status"),
    (
        "ai_bus",
        "Publish loop events to the unified event bus and Hive Mind",
        "every activity line except raw stream kinds",
    ),
    ("detection_oracle", "Annotate commands with detection probability", "before every executed command"),
    (
        "opsec_gate",
        "Pre-execution OPSEC noise gating (allow/warn/confirm/block)",
        "before every executed command, alongside detection_oracle",
    ),
    (
        "defense_validate",
        "Detection rule replay over attack and control logs",
        "on terminal status when rule_path and log files are configured",
    ),
    (
        "closedloop_tune",
        "Baseline vs candidate detection rule comparison with tuning suggestions",
        "on terminal status after defense_validate when both rules are configured",
    ),
    (
        "hunt_verify",
        "Evidence verdicts per chain stage (observed, inferred, not_observed, insufficient)",
        "on terminal status when a hunt design and evidence file exist",
    ),
    (
        "llm_pool",
        "LLM provider pool with circuit breaker and backoff ladder",
        "every pool and agent LLM call while providers trip",
    ),
    ("rl_feedback", "MoE router and RL trainer outcome learning", "after each LLM reply, command and at terminal"),
    ("swan_ensemble", "SWAN ensemble planning (disabled by default)", "planner LLM step when enabled"),
    ("llm_stream", "Stream model deltas into the activity log", "every pool and agent LLM call while supported"),
)

FALLBACK_STAGES: dict[str, dict[str, Any]] = {
    name: {
        "enabled": name != "swan_ensemble",
        "label": label,
        "fires_when": fires,
        "params": {},
    }
    for name, label, fires in STAGE_DEFS
}

_MIN_PROMPT_CHARS = 2000
"""Floor for ``local_llm.prompt_chars``: below this a prompt keeps no usable
tool result plus context, so a misconfigured small value is raised instead of
silently starving every LLM call. Override with
``orchestrator.local_llm.min_prompt_chars``."""

FALLBACK_LIMITS: dict[str, int | float] = {
    "rounds": 10,
    "workers": 3,
    "worker_parallel_cap": 5,
    "heartbeat_sec": 600,
    "wake_debounce_sec": 0.8,
    "intel_sync_sec": 15,
    "enrich_limit": 2,
    "enrich_cooldown_sec": 300,
    "retest_limit": 3,
    "max_intents_per_round": 4,
    "max_worker_steps": 6,
    "verb_timeout_sec": 300,
    "step_delay_sec": 0.5,
    "scan_reuse_sec": 21600,
    "target_concurrency": 3,
    "spray_guard_enabled": False,
    "spray_max_attempts": 20,
    "spray_window_sec": 900,
    "spray_throttle_sleep_sec": 2,
    "detection_budget": 0.0,
}

_BOOLEAN_LIMIT_KEYS = frozenset({"spray_guard_enabled"})

FALLBACK_BUDGET: dict[str, int] = {"max_rounds": 10, "max_toolcalls": 200, "max_findings": 50}

FALLBACK_FINDINGS: dict[str, Any] = {
    "min_evidence_output": 16,
    "max_output_chars": 4000,
    "max_title_chars": 200,
    "redact_secrets": True,
    "max_ledger_bytes": 5_000_000,
}

FALLBACK_PROGRESS: dict[str, Any] = {
    "max_strikes": 3,
    "handoff_on_strikes": True,
    "exploit_classes": ("exploit", "chain", "emulation", "ctf_capture"),
}

FALLBACK_TERMINATION: dict[str, Any] = {
    "mode": "try_hard",
    "max_tokens_per_task": 2_000_000,
    "max_tokens_per_intent": 150_000,
    "wrapup_reserve_pct": 5.0,
    "wrapup_reserve_tokens": 20_000,
}

TERMINATION_MODES: tuple[str, ...] = ("save_tokens", "try_hard")

FALLBACK_LEASES: dict[str, Any] = {
    "enabled": True,
    "ttl_sec": 900.0,
    "heartbeat_sec": 60.0,
}

FALLBACK_SS_CVE: dict[str, Any] = {
    "enabled": True,
    "max_services": 5,
    "max_cves": 5,
    "max_cve_results": 10,
    "llm_summary": False,
    "llm_model": "auto:",
}

FALLBACK_WORKER_COMMS: dict[str, Any] = {
    "enabled": True,
    "max_messages": 6,
    "cross_task_only": True,
}

FALLBACK_HEBB: dict[str, Any] = {
    "enabled": True,
    "max_memories": 5,
    "record_outcomes": True,
}

FALLBACK_CAMPAIGN: dict[str, Any] = {
    "enabled": True,
    "tail_interval_sec": 1.0,
    "max_events_per_tick": 500,
    "retention_days": 30,
    "decrypt_replay": False,
    "max_stream_clients": 8,
    "stream_deadline_sec": 1800,
    "recall_facts": 4,
}

FALLBACK_BEACONING: dict[str, Any] = {
    "enabled": True,
    "catalogue": "config/beaconing.yaml",
    "default_beacon": "go_linux",
    "protocol": "hybrid_pq",
    "allow_legacy_fallback": False,
    "auto_loop_require_full_itinerary": True,
    "mutation_enabled": True,
}

FALLBACK_CHAINS: dict[str, Any] = {
    "extra_dirs": [],
}

FALLBACK_LOCAL_LLM: dict[str, Any] = {
    "model": "local-model",
    "host": "http://127.0.0.1:8080",
    "slots": 1,
    "context_tokens": 65536,
    "prompt_tokens": 3000,
    "response_tokens": 1200,
    "tool_result_tokens": 500,
    "reserve_tokens": 512,
    "temperature": 0.0,
    "top_p": 0.9,
    "seed": 0,
    "enable_thinking": False,
    "stream": True,
    "flash_attention": True,
    "kv_cache_type": "q4_0",
    "batch_size": 512,
    "ubatch_size": 512,
    "threads": 8,
    "gpu_layers": 26,
    "parallel_requests": 1,
    "queue_timeout_sec": 300.0,
    "metrics_enabled": True,
    "prompt_chars": 12000,
    "min_prompt_chars": 2000,
    "local_only": False,
    "failover": "cloud",
}

FALLBACK_HANDOFF: dict[str, Any] = {
    "enabled": False,
    "on_live_beacon": "reuse",
    "rounds": 16,
    "extra_deploy_probability": 0.5,
}

FALLBACK_CREDENTIAL_PROBE: dict[str, Any] = {
    "enabled": True,
    "window_sec": 900.0,
    "max_attempts_per_account": 1,
    "lockout_threshold": 0,
    "strict_host_key": True,
    "min_delay_sec": 0.2,
    "jitter_sec": 0.6,
}

HANDOFF_LIVE_BEACON_POLICIES: tuple[str, ...] = ("new_id", "reuse", "skip")

FALLBACK_EXTERNAL_AGENTS: dict[str, Any] = {
    "enabled": True,
    "source_ref": "827018d47f3966404848d55c8d3411f29e77e298",
    "install_path": "external/.exploit/artex-ultra",
    "bind_host": "127.0.0.1",
    "port": 8787,
    "proxy_port": 8788,
    "allow_remote": False,
    "data_dir": "sessions/external_agent/data",
    "config_dir": "sessions/external_agent",
    "log_dir": "sessions/external_agent/logs",
    "database_mode": "external",
    "database_dsn_env": "LAZY_EXTERNAL_AGENT_DSN",
    "database_image": "postgres:16-alpine",
    "database_name": "external_agent",
    "database_user": "external_agent",
    "database_port": 5433,
    "database_volume": "sessions/external_agent/pgdata",
    "setup_token_env": "LAZY_EXTERNAL_AGENT_SETUP_TOKEN",
    "admin_password_env": "LAZY_EXTERNAL_AGENT_ADMIN_PASSWORD",
    "llm_provider": "",
    "llm_model": "",
    "llm_base_url": "",
    "llm_api_key_env": "",
    "health_path": "/api/health",
    "build_timeout_sec": 900.0,
    "startup_timeout_sec": 90.0,
    "stop_timeout_sec": 15.0,
    "extra_args": [],
}

FALLBACK_OVERLAYS: dict[str, Any] = {
    "addon_dirs": [],
    "playbook_dirs": [],
    "verb_manifest_files": [],
}

FALLBACK_CAPABILITIES: dict[str, Any] = {
    "enabled": True,
    "require_declaration": False,
    "matrix_path": "",
    "extra_permissions": [],
    "extra_evidence": [],
}

FALLBACK_REFERENCE_CORPUS: dict[str, Any] = {
    "enabled": True,
    "root": "",
    "salt_path": "",
    "calibration_weight": 0.25,
    "prior_weight": 0.3,
    "lessons_in_prompt": False,
    "batch_prompt_chars": 96000,
    "pseudonymize": True,
}

DECOY_MODES: tuple[str, ...] = ("off", "page", "deny", "maze")

FALLBACK_DECOY: dict[str, Any] = {
    "mode": "page",
    "operator_allowlist": "127.0.0.1",
}

FALLBACK_MASQUERADE: dict[str, Any] = {
    "enabled": True,
    "profile": "tomcat9",
    "proxy": {
        "enabled": False,
        "bind": "",
        "ports": [],
        "tls_ports": [],
        "backends": {},
        "operator_allowlist": "",
        "tarpit_ms": 0,
        "read_timeout_sec": 5.0,
        "decoy_api": {"enabled": True, "latency_ms": 0},
        "tarpit_maze": {"enabled": True, "links_per_page": 8, "page_delay_ms": 0},
    },
}

FALLBACK_BEHAVIOR_CHECK: dict[str, Any] = {
    "enabled": True,
    "timeout_sec": 2.0,
    "max_services": 5,
    "probe_tls": True,
}

FALLBACK_DECEPTION: dict[str, Any] = {
    "enabled": True,
    "cooldown_sec": 60.0,
    "notify_channels": [],
}

FALLBACK_HONEYTOKENS: dict[str, Any] = {
    "enabled": False,
    "kinds": ["aws_key", "kubeconfig", "ssh_key", "credentials_file", "api_env"],
    "root": "",
    "watch": True,
    "canary_url": "",
}

FALLBACK_MRHYDE: dict[str, Any] = {
    "enabled": False,
}

FALLBACK_EDR: dict[str, Any] = {
    "active": "",
    "manager_host": "",
}

FALLBACK_BOUNDARY: dict[str, Any] = {
    "enabled": True,
}

FALLBACK_AFFINITY: dict[str, Any] = {
    "enabled": False,
    "header": "",
    "header_mode": "off",
    "recovery_mode": "off",
    "prompt_cache_key": "off",
    "ttl_sec": 24 * 3600.0,
}

FALLBACK_EVIDENCE: dict[str, Any] = {
    "citation_enabled": True,
    "citation_max_age_sec": 24 * 3600.0,
    "replay_enabled": True,
}

FALLBACK_PLANNER: dict[str, Any] = {
    "bridge_enabled": True,
}

FALLBACK_LAZYMODE: dict[str, Any] = {
    "enabled": True,
    "max_tokens": 4096,
    "timeout_sec": 180.0,
    "min_model_b": 7.0,
    "repair_attempts": 3,
    "world_ttl_sec": 3600.0,
    "creds_in_prompt": False,
    "backend": "",
}

_LAZYMODE_LEGACY_KEYS: dict[str, str] = {
    "loop_lazymode_first": "enabled",
    "loop_lazymode_max_tokens": "max_tokens",
    "loop_lazymode_timeout": "timeout_sec",
    "loop_lazymode_min_model_b": "min_model_b",
    "loop_lazymode_repair_attempts": "repair_attempts",
    "loop_lazymode_world_ttl": "world_ttl_sec",
    "loop_lazymode_creds_in_prompt": "creds_in_prompt",
    "llm_backend": "backend",
}

FALLBACK_PROMPT_PACKS: dict[str, Any] = {
    "enabled": False,
    "targets": [],
    "backup_suffix": ".lazyown.bak",
    "legacy_signatures": [],
}

FALLBACK_EMULATION: dict[str, Any] = {
    "enabled": True,
    "auto_queue": True,
    "risk_ceiling": "medium",
    "planner_llm_tiebreak": False,
    "operation_dir": "",
    "ttp_state_path": "",
    "technique_requirements": {},
}

FALLBACK_ENVIRONMENT: dict[str, str] = {
    "LAZYOWN_AUTONOMOUS": "0",
    "AUTO_CHAIN_SELECTOR": "1",
    "AUTO_CHAIN_SELECTOR_LAB": "1",
    "AD_LAB_INSTALL_PATH": "sessions/ad-training-lab",
    "GYM_INSTALL_PATH": "sessions/gym-storage",
}

_ENVIRONMENT_BOOL_KEYS = frozenset(
    {
        "LAZYOWN_AUTONOMOUS",
        "AUTO_CHAIN_SELECTOR",
        "AUTO_CHAIN_SELECTOR_LAB",
    }
)

FALLBACK_MODE: str = "redteam"

ENGAGEMENT_MODES: tuple[str, ...] = ("pentest", "redteam", "ctf")

FALLBACK_SINKS: dict[str, bool] = {
    "world_model": True,
    "killchain": True,
    "intel_graph": True,
    "attack_graph": True,
    "c2_surfaces": True,
    "campaign_db": True,
    "objectives": True,
    "event_bus": True,
    "report": True,
    "findings": True,
    "loop_state": True,
}

FALLBACK_PACING: dict[str, Any] = {
    "enabled": True,
    "jitter_pct_min": 0.0,
    "jitter_pct_max": 0.0,
    "edr_pause_ranges": {1: [2.0, 5.0], 2: [5.0, 15.0]},
    "max_delay_sec": 300.0,
    "sleeper_windows": [],
    "round_sleep_sec": 0.0,
}

SLEEPER_WINDOW_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")

DEFAULT_STAGES: dict[str, bool] = {name: bool(data["enabled"]) for name, data in FALLBACK_STAGES.items()}

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {
    "at": 0.0,
    "stages": None,
    "verbs": None,
    "document": None,
    "document_path": "",
    "document_at": 0.0,
    "document_version": 0,
    "profiles": None,
    "profiles_version": -1,
}
CACHE_TTL_SEC = 1.0


def _invalidate() -> None:
    """Drop the merged-view cache after a write."""
    with _CACHE_LOCK:
        _CACHE["stages"] = None
        _CACHE["verbs"] = None
        _CACHE["document"] = None
        _CACHE["document_path"] = ""
        _CACHE["at"] = 0.0
        _CACHE["document_at"] = 0.0
        _CACHE["document_version"] += 1
        _CACHE["profiles"] = None
        _CACHE["profiles_version"] = -1


def reload() -> None:
    """Invalidate every merged view after an external configuration change."""
    _invalidate()


def _payload() -> dict:
    """Load the live payload mapping (empty on failure)."""
    try:
        from core.config import load_payload

        return dict(load_payload() or {})
    except Exception:
        return {}


def _section(payload: dict | None = None) -> dict:
    """Return the ``orchestrator`` payload section."""
    return dict((payload if payload is not None else _payload()).get("orchestrator") or {})


def _save(payload: dict) -> None:
    """Persist the payload through core.config and refresh the cache."""
    from core.config import save_payload

    save_payload(payload)
    _invalidate()


def _read_yaml(path: Path | str | None = None) -> dict:
    """Read the orchestration YAML, returning an empty mapping on failure.

    The default document is cached for :data:`CACHE_TTL_SEC` seconds, the
    same window the merged stage and verb views use: every config section
    accessor goes through this parse, and an engagement reads them hundreds
    of times per command. Explicit paths are never cached (tests and
    tooling read throwaway files), and :func:`reload` clears the entry.
    """
    target = Path(path or ORCHESTRATOR_YAML_PATH)
    cacheable = path is None
    if cacheable:
        with _CACHE_LOCK:
            cached = _CACHE["document"]
            fresh = (
                cached is not None
                and _CACHE["document_path"] == str(target)
                and (time.monotonic() - float(_CACHE["document_at"])) < CACHE_TTL_SEC
            )
        if fresh:
            return copy.deepcopy(cached)
    if yaml is None:
        log.warning("PyYAML is unavailable; orchestrator YAML disabled")
        return {}
    try:
        if not target.is_file() or target.stat().st_size > _MAX_YAML_BYTES:
            return {}
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            loader = getattr(yaml, "CSafeLoader", None)
            data = yaml.load(handle, Loader=loader) if loader is not None else yaml.safe_load(handle)
    except Exception as exc:
        log.warning("orchestrator YAML unreadable at %s: %s", target, exc)
        return {}
    if not isinstance(data, dict):
        log.warning("orchestrator YAML at %s is not a mapping", target)
        return {}
    errors = validate_config(data)
    if errors:
        log.warning("orchestrator YAML invalid at %s: %s", target, "; ".join(errors))
        return {}
    if cacheable:
        with _CACHE_LOCK:
            _CACHE["document"] = copy.deepcopy(data)
            _CACHE["document_path"] = str(target)
            _CACHE["document_at"] = time.monotonic()
            _CACHE["document_version"] += 1
    return data


def _fallback_profile() -> dict[str, Any]:
    """Return the synthetic profile used when YAML is absent."""
    return {
        "description": "Built-in fallback profile.",
        "extends": "",
        "stages": copy.deepcopy(FALLBACK_STAGES),
        "limits": dict(FALLBACK_LIMITS),
        "budget": dict(FALLBACK_BUDGET),
        "pacing": copy.deepcopy(FALLBACK_PACING),
        "environment": dict(FALLBACK_ENVIRONMENT),
        "chain": "apt_chain",
        "playbook": "rocke",
        "sinks": dict(FALLBACK_SINKS),
        "reference_corpus": dict(FALLBACK_REFERENCE_CORPUS),
        "capabilities": copy.deepcopy(FALLBACK_CAPABILITIES),
        "chains": dict(FALLBACK_CHAINS),
        "local_llm": dict(FALLBACK_LOCAL_LLM),
        "overlays": copy.deepcopy(FALLBACK_OVERLAYS),
        "lazymode": dict(FALLBACK_LAZYMODE),
    }


def _merge_stage(base: dict, override: dict) -> dict:
    """Merge one stage override, keeping parent values for absent keys."""
    merged = copy.deepcopy(base)
    for key in ("enabled", "label", "fires_when"):
        if key in override:
            merged[key] = override[key]
    if isinstance(override.get("params"), dict):
        merged.setdefault("params", {})
        merged["params"].update(override["params"])
    merged.setdefault("enabled", True)
    merged.setdefault("label", "")
    merged.setdefault("fires_when", "")
    merged.setdefault("params", {})
    return merged


_STRUCTURAL_PROFILE_KEYS = frozenset({"extends", "description", "stages", "harness", "chain", "playbook", "mode"})


def _merge_profile(parent: dict, child: dict) -> dict:
    """Merge a child profile over its parent.

    Structural keys (``stages`` and the scalar selectors) keep their special
    handling; every other mapping section (``limits``, ``local_llm``,
    ``reference_corpus``, ``chains``, ``overlays``, ``hebb``, ...) is merged
    shallowly so a profile can override any documented orchestrator section
    without the merge function having to enumerate it.
    """
    merged = copy.deepcopy(parent)
    merged["extends"] = str(child.get("extends", "") or "")
    if child.get("description") is not None:
        merged["description"] = str(child.get("description") or "")
    stages = dict(merged.get("stages") or {})
    for name, override in (child.get("stages") or {}).items():
        stages[name] = _merge_stage(stages.get(name, {}), override)
    merged["stages"] = stages
    for key, value in child.items():
        if key in _STRUCTURAL_PROFILE_KEYS:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            section = dict(merged.get(key) or {})
            section.update(value)
            merged[key] = section
        else:
            merged[key] = copy.deepcopy(value)
    for key in ("chain", "playbook", "mode"):
        if child.get(key) is not None:
            merged[key] = str(child.get(key) or "")
    if child.get("harness") is not None:
        merged["harness"] = bool(child.get("harness"))
    return merged


def _resolve_profile(name: str, raw_profiles: dict, stack: tuple[str, ...] = ()) -> dict:
    """Resolve one profile, following ``extends`` with cycle protection."""
    if name in stack:
        raise ValueError(f"profile extends cycle: {' -> '.join((*stack, name))}")
    raw = raw_profiles[name]
    parent_name = str(raw.get("extends", "") or "")
    if parent_name:
        if parent_name not in raw_profiles:
            raise ValueError(f"unknown parent profile: {parent_name!r}")
        parent = _resolve_profile(parent_name, raw_profiles, (*stack, name))
    else:
        parent = _fallback_profile()
    return _merge_profile(parent, raw)


def _document_fresh_locked(target: Path) -> bool:
    """Return whether the cached default document is still within its TTL."""
    cached = _CACHE["document"]
    return (
        cached is not None
        and _CACHE["document_path"] == str(target)
        and (time.monotonic() - float(_CACHE["document_at"])) < CACHE_TTL_SEC
    )


def _resolved_profiles() -> dict[str, dict]:
    """Return the shared resolved-profile mapping, cached per document version."""
    with _CACHE_LOCK:
        cached = _CACHE.get("profiles")
        fresh = _document_fresh_locked(Path(ORCHESTRATOR_YAML_PATH))
        if cached is not None and fresh and _CACHE.get("profiles_version") == _CACHE.get("document_version"):
            return cached
    data = _read_yaml()
    raw_profiles = data.get("profiles") or {}
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        return {"default": _fallback_profile()}
    resolved: dict[str, dict] = {}
    for name in raw_profiles:
        try:
            resolved[str(name)] = _resolve_profile(str(name), raw_profiles)
        except ValueError as exc:
            log.warning("Skipping profile %s: %s", name, exc)
    result = resolved or {"default": _fallback_profile()}
    with _CACHE_LOCK:
        _CACHE["profiles"] = result
        _CACHE["profiles_version"] = _CACHE.get("document_version", 0)
    return result


def profiles() -> dict[str, dict]:
    """Return every resolved profile, including inherited values."""
    return copy.deepcopy(_resolved_profiles())


def _default_profile_name(data: dict | None = None, available: dict[str, dict] | None = None) -> str:
    """Return the configured default profile name."""
    document = data if data is not None else _read_yaml()
    name = str(document.get("default_profile", "") or "")
    profiles_map = available if available is not None else _resolved_profiles()
    if name in profiles_map:
        return name
    return "default" if "default" in profiles_map else next(iter(profiles_map))


def active_profile() -> str:
    """Return the profile selected by the payload, falling back safely."""
    available = _resolved_profiles()
    selected = str(_section().get("profile", "") or "")
    if selected in available:
        return selected
    fallback = _default_profile_name(available=available)
    if selected and selected not in available:
        log.warning("Unknown orchestrator profile %r; using %r", selected, fallback)
    return fallback


def profile_config(name: str = "") -> dict:
    """Return one resolved profile by name, or the active profile."""
    available = _resolved_profiles()
    wanted = str(name or active_profile())
    profile = available.get(wanted)
    if profile is None:
        profile = available[_default_profile_name(available=available)]
    return copy.deepcopy(profile)


def set_profile(name: str) -> dict:
    """Persist the active profile name.

    Args:
        name: Profile declared in the YAML or the fallback table.

    Returns:
        The resolved profile after persisting.

    Raises:
        KeyError: Unknown profile name.
    """
    available = profiles()
    wanted = str(name or "").strip()
    if wanted not in available:
        raise KeyError(f"unknown profile: {wanted}")
    payload = _payload()
    section = dict(payload.get("orchestrator") or {})
    section["profile"] = wanted
    payload["orchestrator"] = section
    _save(payload)
    return profile_config(wanted)


def set_harness(enabled: bool) -> dict:
    """Persist the deterministic-harness toggle in the payload.

    When enabled, the harness profile is also selected so the loop and
    the factory agree on a local-only, deterministic regime.

    Args:
        enabled: True engages the harness; False disables the flag and
            restores the previous profile selection.

    Returns:
        A ``{"harness": bool, "profile": str}`` summary after persisting.
    """
    payload = _payload()
    section = dict(payload.get("orchestrator") or {})
    section["harness"] = bool(enabled)
    if enabled and section.get("profile") != "default":
        section.setdefault("profile", active_profile())
        section["profile"] = "harness"
    payload["orchestrator"] = section
    _save(payload)
    try:
        current = profile_config() if not bool(enabled) else profile_config("harness")
    except Exception:
        current = {}
    return {
        "harness": bool(enabled),
        "profile": str(section.get("profile", "") or ""),
        "chain": str(current.get("chain", "") or ""),
    }


def limits() -> dict:
    """Return resolved numeric limits for the active profile."""
    merged = dict(FALLBACK_LIMITS)
    merged.update(profile_config().get("limits") or {})
    return merged


def budget() -> dict:
    """Return resolved budgets for the active profile."""
    merged = dict(FALLBACK_BUDGET)
    merged.update(profile_config().get("budget") or {})
    return merged


def findings_config() -> dict[str, Any]:
    """Return resolved findings-ledger settings for the active profile.

    Merges precedence: module fallbacks < YAML profile ``findings`` <
    payload ``orchestrator.findings``. Boolean fields coerce to bool so a
    YAML string can never disable redaction by accident.

    Returns:
        Mapping with min evidence length, caps and the redaction toggle.
    """
    merged = dict(FALLBACK_FINDINGS)
    merged.update(profile_config().get("findings") or {})
    merged.update(_section().get("findings") or {})
    merged["redact_secrets"] = bool(merged.get("redact_secrets", True))
    for key in ("min_evidence_output", "max_output_chars", "max_title_chars", "max_ledger_bytes"):
        try:
            merged[key] = max(0, int(merged.get(key, 0) or 0))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_FINDINGS[key]
    return merged


def progress_config() -> dict[str, Any]:
    """Return resolved goal-progress strikethreshold settings.

    ``max_strikes`` counts consecutive rounds without objective progress
    (facts/findings/verdicts/goals); reaching it stops the loop with a
    handoff instead of burning rounds. Exploit classes list the outcome
    kinds that count as objective progress when they succeed.

    Returns:
        Mapping with max_strikes, handoff toggle and exploit classes.
    """
    merged = dict(FALLBACK_PROGRESS)
    merged.update(profile_config().get("progress") or {})
    merged.update(_section().get("progress") or {})
    try:
        merged["max_strikes"] = min(20, max(1, int(merged.get("max_strikes", 3) or 3)))
    except (TypeError, ValueError):
        merged["max_strikes"] = FALLBACK_PROGRESS["max_strikes"]
    merged["handoff_on_strikes"] = bool(merged.get("handoff_on_strikes", True))
    classes = merged.get("exploit_classes")
    if isinstance(classes, (list, tuple)):
        merged["exploit_classes"] = tuple(str(c) for c in classes if str(c))
    else:
        merged["exploit_classes"] = FALLBACK_PROGRESS["exploit_classes"]
    return merged


_PACING_NONNEGATIVE_KEYS = ("max_delay_sec", "round_sleep_sec")
_PACING_SIGNED_KEYS = ("jitter_pct_min", "jitter_pct_max")
_PACING_NUMERIC_KEYS = _PACING_NONNEGATIVE_KEYS + _PACING_SIGNED_KEYS


FALLBACK_LOOP_INTEL: dict[str, dict[str, Any]] = {
    "task_brief": {"enabled": True, "max_chars": 2200},
    "capability_ledger": {"enabled": True},
    "hypotheses": {"enabled": True},
    "duplicate_intents": {"enabled": True},
    "planning_continuations": {"enabled": True},
    "execution_guards": {
        "enabled": True,
        "poll_repeat": 3,
        "fail_repeat": 3,
        "sweep_repeat": 5,
        "response_hash": True,
        "shadow": False,
    },
    "tool_rag": {"enabled": False, "top_k": 12},
    "context_telemetry": {"enabled": False},
    "cache_prefix": {"enabled": True},
    "coverage_frontier": {"enabled": True, "top_n": 10},
    "discovery_gate": {"enabled": True},
    "lessons": {"enabled": True, "mode": "shadow"},
    "ask_operator": {"enabled": True, "timeout_sec": 900},
    "dreamer": {"enabled": False, "min_records": 6, "max_candidates": 8, "cooldown_sec": 300},
    "triage_model": {"enabled": False, "min_confidence": 0.5},
    "turbo": {"enabled": False},
    "noise_governor": {"enabled": False, "rps": 2.0, "burst": 4, "max_in_flight": 1},
    "ttp_metrics": {"enabled": True},
    "credit": {"enabled": True, "mode": "observe", "min_samples": 50, "prior_weight": 5.0},
    "codemode_pairs": {"enabled": True, "max_rows": 500, "max_script_chars": 6000},
    "model_feedback": {"enabled": True, "max_rows": 5000},
    "model_trust": {
        "enabled": True,
        "enforce": False,
        "min_samples": 20,
        "max_ece": 0.15,
        "max_brier": 0.25,
        "min_member_calls": 5,
        "min_member_success": 0.25,
    },
    "sensor_priors": {
        "enabled": True,
        "min_cluster_observations": 3,
        "max_recipes": 4,
        "min_success_rate": 0.5,
    },
    "plan_contract": {"enabled": True, "mode": "shadow"},
    "risk_budget": {
        "enabled": True,
        "mode": "observe",
        "limit": 8.0,
        "campaign_limit": 24.0,
        "go_quiet": False,
        "cooldown_sec": 120,
        "decay_per_min": 0.25,
    },
    "falsifier": {
        "enabled": True,
        "mode": "shadow",
        "enforce": False,
        "quarantine": True,
        "threshold": 0.6,
        "too_easy_sec": 3.0,
        "challenger": False,
    },
    "egress_sandbox": {"enabled": True, "mode": "auto"},
    "runtime_guard": {
        "enabled": True,
        "mode": "enforce",
        "fail_closed": True,
        "chain_enabled": True,
        "exploit_enabled": True,
        "read_only_first_contact": True,
        "read_only_mode": False,
        "risk_engine_enabled": True,
        "restrict_threshold": 0.45,
        "pause_threshold": 0.75,
        "quarantine_threshold": 0.9,
        "max_events": 5000,
        "taint_ttl_sec": 900,
        "taint_max": 64,
    },
    "egress_guard": {
        "enabled": True,
        "mode": "monitor",
        "allowlist": ["*"],
        "ports": [],
    },
    "output_language": {"enabled": True, "language": "en"},
    "workspace": {
        "enabled": True,
        "root": "workspace",
        "max_file_bytes": 2_000_000,
        "max_list": 500,
        "allow_delete": False,
    },
    "content_policy": {"enabled": True, "mode": "enforce"},
    "episode_memory": {"enabled": True, "recall": True, "max_episodes": 200, "recall_limit": 3},
    "apt_persona": {"enabled": True, "late_phase_only": True, "mode": "compact"},
    "defender_agent": {"enabled": False, "mode": "sensor_only", "head_start_sec": 1800},
    "management_plane": {"enabled": True, "reuse": False},
    "execution_integrity": {"enabled": True, "mode": "enforce", "max_records": 5000},
    "consequence_approval": {
        "enabled": True,
        "gated_classes": ["disruptive", "destructive"],
        "auto_classify": False,
    },
}


def loop_intel_config(name: str) -> dict[str, Any]:
    """Return one resolved loop-intelligence feature section.

    Precedence is module fallback < YAML profile ``loop_intel.<name>`` <
    payload ``orchestrator.loop_intel.<name>``. Unknown names return an empty
    mapping so a caller can gate a new feature without editing this module.

    Args:
        name: Feature key, for example ``task_brief`` or ``tool_rag``.

    Returns:
        The merged mapping for that feature.
    """
    key = str(name or "")
    merged = copy.deepcopy(FALLBACK_LOOP_INTEL.get(key, {}))
    for source in (
        (profile_config().get("loop_intel") or {}).get(key) or {},
        (_section().get("loop_intel") or {}).get(key) or {},
    ):
        if isinstance(source, dict):
            merged.update(copy.deepcopy(source))
    if "enabled" in merged:
        raw = merged["enabled"]
        merged["enabled"] = (
            str(raw).strip().lower() not in ("0", "false", "no", "off", "") if isinstance(raw, str) else bool(raw)
        )
    for numeric in (
        "top_k",
        "poll_repeat",
        "fail_repeat",
        "sweep_repeat",
        "top_n",
        "max_chars",
        "max_records",
        "max_candidates",
        "cooldown_sec",
        "rps",
        "burst",
        "max_in_flight",
        "cache_ttl_sec",
        "min_confidence",
        "timeout_sec",
    ):
        if numeric not in merged:
            continue
        try:
            value = float(merged[numeric])
            if numeric == "min_confidence":
                merged[numeric] = min(1.0, max(0.0, value))
            elif numeric == "rps":
                merged[numeric] = max(0.1, value)
            else:
                merged[numeric] = max(0, int(value))
        except (TypeError, ValueError):
            merged[numeric] = FALLBACK_LOOP_INTEL.get(key, {}).get(numeric, 0)
    return merged


def pacing() -> dict[str, Any]:
    """Return resolved pacing settings for the active profile.

    Precedence: module fallbacks < YAML profile ``pacing`` < payload
    ``orchestrator.pacing``. ``edr_pause_ranges`` maps a defense level
    to a ``[low, high]`` quiet-period range in seconds; ``jitter_pct_*``
    scales the drawn delay (signed percentages allowed, e.g. -30..60);
    ``sleeper_windows`` lists ``HH:MM-HH:MM`` quiet windows during which
    every inter-step and inter-round sleep extends to the window end.

    Returns:
        Mapping with the merged pacing knobs.
    """
    merged = copy.deepcopy(FALLBACK_PACING)
    merged.update(profile_config().get("pacing") or {})
    merged.update(_section().get("pacing") or {})
    for key in _PACING_NONNEGATIVE_KEYS:
        try:
            merged[key] = max(0.0, float(merged.get(key, 0.0) or 0.0))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_PACING[key]
    for key in _PACING_SIGNED_KEYS:
        try:
            merged[key] = float(merged.get(key, 0.0) or 0.0)
        except (TypeError, ValueError):
            merged[key] = FALLBACK_PACING[key]
    ranges = merged.get("edr_pause_ranges")
    if isinstance(ranges, dict):
        normalized: dict[int, tuple[float, float]] = {}
        for level, bounds in ranges.items():
            try:
                low, high = float(bounds[0]), float(bounds[1])
            except (TypeError, ValueError, IndexError):
                continue
            if 0 <= low <= high:
                normalized[int(level)] = (low, high)
        merged["edr_pause_ranges"] = normalized
    else:
        merged["edr_pause_ranges"] = dict(FALLBACK_PACING["edr_pause_ranges"])
    windows = merged.get("sleeper_windows")
    if isinstance(windows, (list, tuple)):
        merged["sleeper_windows"] = tuple(str(window) for window in windows)
    else:
        merged["sleeper_windows"] = ()
    merged["enabled"] = bool(merged.get("enabled", True))
    return merged


def set_pacing(key: str, value: Any) -> dict[str, Any]:
    """Persist one pacing override in the payload section.

    Args:
        key: Pacing knob declared in :data:`FALLBACK_PACING`.
        value: New value (persisted verbatim; readers coerce).

    Returns:
        The resolved pacing mapping after persisting.

    Raises:
        KeyError: Unknown pacing key.
    """
    if key not in FALLBACK_PACING:
        raise KeyError(f"unknown pacing key: {key}")
    payload = _payload()
    section = dict(payload.get("orchestrator") or {})
    pacing_section = dict(section.get("pacing") or {})
    pacing_section[key] = value
    section["pacing"] = pacing_section
    payload["orchestrator"] = section
    _save(payload)
    return pacing()


def termination() -> dict[str, Any]:
    """Return resolved termination policy settings for the active profile.

    ``mode`` selects between ``save_tokens`` (wrap up cleanly once the
    token budget is spent) and ``try_hard`` (keep the loop alive and
    degrade to the deterministic layer). Token caps and the wrap-up
    reserve are enforced by ``modules.loop.tokens.TerminationPolicy``.

    Returns:
        Mapping with mode, token caps and reserve knobs.
    """
    merged = dict(FALLBACK_TERMINATION)
    merged.update(profile_config().get("termination") or {})
    merged.update(_section().get("termination") or {})
    mode = str(merged.get("mode") or FALLBACK_TERMINATION["mode"]).strip().lower()
    merged["mode"] = mode if mode in TERMINATION_MODES else FALLBACK_TERMINATION["mode"]
    for key in ("max_tokens_per_task", "max_tokens_per_intent", "wrapup_reserve_tokens"):
        try:
            merged[key] = max(0, int(merged.get(key, 0) or 0))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_TERMINATION[key]
    try:
        merged["wrapup_reserve_pct"] = min(50.0, max(0.0, float(merged.get("wrapup_reserve_pct", 0.0) or 0.0)))
    except (TypeError, ValueError):
        merged["wrapup_reserve_pct"] = FALLBACK_TERMINATION["wrapup_reserve_pct"]
    return merged


def leases_config() -> dict[str, Any]:
    """Return resolved claim-lease settings for the active profile.

    Returns:
        Mapping with ``enabled``, ``ttl_sec`` and ``heartbeat_sec``.
    """
    merged = dict(FALLBACK_LEASES)
    merged.update(profile_config().get("leases") or {})
    merged.update(_section().get("leases") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    for key in ("ttl_sec", "heartbeat_sec"):
        try:
            merged[key] = max(1.0, float(merged.get(key, 0.0) or 0.0))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_LEASES[key]
    return merged


def boundary_config() -> dict[str, Any]:
    """Return resolved untrusted-boundary settings for the active profile.

    Returns:
        Mapping with the ``enabled`` toggle (default True).
    """
    merged = dict(FALLBACK_BOUNDARY)
    merged.update(profile_config().get("boundary") or {})
    merged.update(_section().get("boundary") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    return merged


def affinity_config() -> dict[str, Any]:
    """Return resolved provider session-affinity settings.

    Returns:
        Mapping with ``enabled``, ``header``, ``header_mode``
        (off/auto/custom), ``recovery_mode`` (off/auto),
        ``prompt_cache_key`` (off/auto/session) and ``ttl_sec``.
    """
    merged = dict(FALLBACK_AFFINITY)
    merged.update(profile_config().get("affinity") or {})
    merged.update(_section().get("affinity") or {})
    merged["enabled"] = bool(merged.get("enabled", False))
    for key, allowed in (
        ("header_mode", ("off", "auto", "custom")),
        ("recovery_mode", ("off", "auto")),
        ("prompt_cache_key", ("off", "auto", "session")),
    ):
        value = str(merged.get(key, "off") or "off").strip().lower()
        merged[key] = value if value in allowed else "off"
    try:
        merged["ttl_sec"] = max(0.0, float(merged.get("ttl_sec", FALLBACK_AFFINITY["ttl_sec"])))
    except (TypeError, ValueError):
        merged["ttl_sec"] = FALLBACK_AFFINITY["ttl_sec"]
    return merged


def evidence_config() -> dict[str, Any]:
    """Return resolved verbatim-citation and replay settings.

    Returns:
        Mapping with ``citation_enabled``, ``citation_max_age_sec`` and
        ``replay_enabled``.
    """
    merged = dict(FALLBACK_EVIDENCE)
    merged.update(profile_config().get("evidence") or {})
    merged.update(_section().get("evidence") or {})
    merged["citation_enabled"] = bool(merged.get("citation_enabled", True))
    merged["replay_enabled"] = bool(merged.get("replay_enabled", True))
    try:
        merged["citation_max_age_sec"] = max(1.0, float(merged.get("citation_max_age_sec", 0.0) or 0.0))
    except (TypeError, ValueError):
        merged["citation_max_age_sec"] = FALLBACK_EVIDENCE["citation_max_age_sec"]
    return merged


def planner_config() -> dict[str, Any]:
    """Return resolved planner-consolidation settings for the active profile.

    ``bridge_enabled`` feeds the technique planner's ranked candidates
    into the loop intent frontier (single pipeline instead of two
    parallel planners).

    Returns:
        Mapping with the ``bridge_enabled`` toggle.
    """
    merged = dict(FALLBACK_PLANNER)
    merged.update(profile_config().get("planner") or {})
    merged.update(_section().get("planner") or {})
    merged["bridge_enabled"] = bool(merged.get("bridge_enabled", True))
    return merged


def lazymode_config() -> dict[str, Any]:
    """Return resolved code-mode worker settings.

    Precedence: module fallback < YAML profile ``lazymode`` < legacy flat
    payload keys (``loop_lazymode_*`` / ``llm_backend``) < payload
    ``orchestrator.lazymode``.

    Returns:
        Mapping with ``enabled``, ``max_tokens``, ``timeout_sec``,
        ``min_model_b``, ``repair_attempts``, ``world_ttl_sec``,
        ``creds_in_prompt`` (compatibility availability hint; prompt
        credential lines never expose plaintext secrets) and ``backend``.
    """
    merged = dict(FALLBACK_LAZYMODE)
    merged.update(profile_config().get("lazymode") or {})
    payload = _payload()
    for legacy_key, resolved_key in _LAZYMODE_LEGACY_KEYS.items():
        if legacy_key in payload:
            merged[resolved_key] = payload[legacy_key]
    structured = _section(payload).get("lazymode") or {}
    if isinstance(structured, dict):
        merged.update(structured)
    raw_enabled = merged.get("enabled", True)
    merged["enabled"] = (
        str(raw_enabled).strip().lower() not in ("0", "false", "no", "off", "")
        if isinstance(raw_enabled, str)
        else bool(raw_enabled)
    )
    raw_creds = merged.get("creds_in_prompt", False)
    merged["creds_in_prompt"] = (
        str(raw_creds).strip().lower() not in ("0", "false", "no", "off", "")
        if isinstance(raw_creds, str)
        else bool(raw_creds)
    )
    for key, fallback, minimum in (
        ("max_tokens", FALLBACK_LAZYMODE["max_tokens"], 1),
        ("timeout_sec", FALLBACK_LAZYMODE["timeout_sec"], 1.0),
        ("min_model_b", FALLBACK_LAZYMODE["min_model_b"], 0.1),
        ("world_ttl_sec", FALLBACK_LAZYMODE["world_ttl_sec"], 1.0),
    ):
        try:
            value = float(merged.get(key, fallback))
        except (TypeError, ValueError):
            value = float(fallback)
        if value < minimum:
            value = float(fallback)
        merged[key] = int(value) if key == "max_tokens" else value
    try:
        merged["repair_attempts"] = max(0, min(8, int(merged.get("repair_attempts", 3))))
    except (TypeError, ValueError):
        merged["repair_attempts"] = FALLBACK_LAZYMODE["repair_attempts"]
    merged["backend"] = str(merged.get("backend", "") or "").strip().lower()
    return merged


def handoff_config(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return resolved foothold-to-beacon handoff settings.

    Precedence: module fallback < YAML profile ``handoff`` < legacy payload
    ``loop_beacon_handoff`` (enabled only) < payload
    ``orchestrator.handoff``.

    Args:
        payload: Optional payload mapping override (tests).

    Returns:
        Mapping with ``enabled``, ``on_live_beacon`` (``new_id``, ``reuse``
        or ``skip``) and bounded ``rounds``.
    """
    merged = dict(FALLBACK_HANDOFF)
    merged.update(profile_config().get("handoff") or {})
    data = payload if payload is not None else _payload()
    if "loop_beacon_handoff" in data:
        merged["enabled"] = data.get("loop_beacon_handoff")
    section = _section(data).get("handoff") or {}
    if isinstance(section, dict):
        merged.update(section)
    raw_enabled = merged.get("enabled", False)
    merged["enabled"] = (
        str(raw_enabled).strip().lower() not in ("0", "false", "no", "off", "")
        if isinstance(raw_enabled, str)
        else bool(raw_enabled)
    )
    policy = str(merged.get("on_live_beacon", "reuse") or "reuse").strip().lower()
    merged["on_live_beacon"] = policy if policy in HANDOFF_LIVE_BEACON_POLICIES else "reuse"
    try:
        merged["rounds"] = max(1, min(100, int(merged.get("rounds", 16) or 16)))
    except (TypeError, ValueError):
        merged["rounds"] = FALLBACK_HANDOFF["rounds"]
    try:
        merged["extra_deploy_probability"] = min(1.0, max(0.0, float(merged.get("extra_deploy_probability", 0.5))))
    except (TypeError, ValueError):
        merged["extra_deploy_probability"] = FALLBACK_HANDOFF["extra_deploy_probability"]
    return merged


def credential_probe_config(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return resolved credential-validation pacing and SSH host-key settings.

    Precedence: module fallback < YAML profile ``credential_probe`` < payload
    ``orchestrator.credential_probe``.

    Args:
        payload: Optional payload mapping override.

    Returns:
        Mapping with ``enabled``, ``window_sec``, ``max_attempts_per_account``,
        ``lockout_threshold`` and ``strict_host_key``.
    """
    merged = dict(FALLBACK_CREDENTIAL_PROBE)
    merged.update(profile_config().get("credential_probe") or {})
    data = payload if payload is not None else _payload()
    section = _section(data).get("credential_probe") or {}
    if isinstance(section, dict):
        merged.update(section)
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["strict_host_key"] = bool(merged.get("strict_host_key", True))
    for key, fallback, minimum in (
        ("window_sec", FALLBACK_CREDENTIAL_PROBE["window_sec"], 1.0),
        ("max_attempts_per_account", 1, 0),
        ("lockout_threshold", 0, 0),
        ("min_delay_sec", FALLBACK_CREDENTIAL_PROBE["min_delay_sec"], 0.0),
        ("jitter_sec", FALLBACK_CREDENTIAL_PROBE["jitter_sec"], 0.0),
    ):
        try:
            raw = merged.get(key, fallback)
            value = fallback if raw is None else raw
            merged[key] = (
                max(minimum, int(value))
                if key in ("max_attempts_per_account", "lockout_threshold")
                else max(minimum, float(value))
            )
        except (TypeError, ValueError):
            merged[key] = fallback
    return merged


def external_agents_config(profile: str = "external_agent", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return resolved configuration for one external agent integration.

    Precedence: module fallback < YAML profile ``external_agents.<profile>``
    < payload ``orchestrator.external_agents.<profile>``.

    Args:
        profile: Integration profile name.
        payload: Optional payload mapping override.

    Returns:
        Normalized mapping; secrets are only referenced by environment-variable
        names, never by value.
    """
    name = str(profile or "external_agent").strip() or "external_agent"
    merged = dict(FALLBACK_EXTERNAL_AGENTS)
    merged["extra_args"] = list(FALLBACK_EXTERNAL_AGENTS.get("extra_args") or [])
    for section in (
        (profile_config().get("external_agents") or {}),
        (_section(payload).get("external_agents") or {}),
    ):
        if not isinstance(section, dict):
            continue
        entry = section.get(name)
        if isinstance(entry, dict):
            merged.update(entry)
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["allow_remote"] = bool(merged.get("allow_remote", False))
    for key in ("port", "proxy_port", "database_port"):
        try:
            merged[key] = max(1, min(65535, int(merged.get(key, FALLBACK_EXTERNAL_AGENTS[key]))))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_EXTERNAL_AGENTS[key]
    for key in ("build_timeout_sec", "startup_timeout_sec", "stop_timeout_sec"):
        try:
            merged[key] = max(1.0, float(merged.get(key, FALLBACK_EXTERNAL_AGENTS[key])))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_EXTERNAL_AGENTS[key]
    raw_args = merged.get("extra_args") or []
    if isinstance(raw_args, str):
        raw_args = raw_args.split()
    merged["extra_args"] = [str(item) for item in raw_args if str(item) and "\x00" not in str(item)]
    for key in (
        "source_ref",
        "install_path",
        "bind_host",
        "data_dir",
        "config_dir",
        "log_dir",
        "database_mode",
        "database_dsn_env",
        "database_image",
        "database_name",
        "database_user",
        "database_volume",
        "setup_token_env",
        "admin_password_env",
        "llm_provider",
        "llm_model",
        "llm_base_url",
        "llm_api_key_env",
        "health_path",
    ):
        merged[key] = str(merged.get(key, FALLBACK_EXTERNAL_AGENTS[key]) or "").strip()
    if merged["database_mode"] not in ("external", "docker"):
        merged["database_mode"] = "external"
    if not merged["health_path"].startswith("/"):
        merged["health_path"] = FALLBACK_EXTERNAL_AGENTS["health_path"]
    return merged


def environment(profile: str = "") -> dict[str, str]:
    """Return normalized process-environment knobs for one loop profile.

    Precedence is module fallback < YAML profile ``environment`` < payload
    ``orchestrator.environment``. Explicit process-environment variables are
    applied later by :func:`applied_environment` and retain highest priority.

    Args:
        profile: Optional profile name; blank uses the active profile.

    Returns:
        Normalized string values suitable for ``os.environ``.
    """
    merged = dict(FALLBACK_ENVIRONMENT)
    merged.update(profile_config(profile).get("environment") or {})
    merged.update(_section().get("environment") or {})
    normalized: dict[str, str] = {}
    for key, fallback in FALLBACK_ENVIRONMENT.items():
        value = merged.get(key, fallback)
        if key in _ENVIRONMENT_BOOL_KEYS:
            normalized[key] = "0" if str(value).strip().lower() in ("0", "false", "no", "off") else "1"
            continue
        text = str(value or fallback).strip()
        normalized[key] = text or fallback
    return normalized


def ad_lab_install_path(profile: str = "") -> Path:
    """Resolve the configurable AD lab installation root.

    Relative paths are repository-rooted; absolute paths, including operator
    mounted drives, are preserved.

    Args:
        profile: Optional profile name; blank uses the active profile.

    Returns:
        Absolute installation path without creating it.
    """
    raw = os.environ.get("AD_LAB_INSTALL_PATH", environment(profile)["AD_LAB_INSTALL_PATH"])
    configured = Path(raw).expanduser()
    return configured if configured.is_absolute() else BASE_DIR / configured


@contextlib.contextmanager
def applied_environment(profile: str = ""):
    """Apply configured environment values without overriding explicit exports.

    Only variables absent from the process are inserted, and every inserted
    value is removed on exit. Nested loop runs therefore preserve the outer
    run and an operator's pre-existing environment always wins.

    Args:
        profile: Optional profile name; blank uses the active profile.

    Yields:
        The normalized configured mapping.
    """
    configured = environment(profile)
    inserted: list[str] = []
    for key, value in configured.items():
        if key not in os.environ:
            os.environ[key] = value
            inserted.append(key)
    try:
        yield configured
    finally:
        for key in inserted:
            os.environ.pop(key, None)


def ss_cve_config() -> dict[str, Any]:
    """Return resolved CVE-context settings for the ``ss`` command.

    Precedence: module fallback < YAML profile ``ss_cve`` < payload
    ``orchestrator.ss_cve``.

    Returns:
        Mapping with ``enabled``, ``max_services``, ``max_cves``,
        ``max_cve_results``, ``llm_summary`` and ``llm_model``.
    """
    merged = dict(FALLBACK_SS_CVE)
    merged.update(profile_config().get("ss_cve") or {})
    merged.update(_section().get("ss_cve") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["llm_summary"] = bool(merged.get("llm_summary", False))
    for key in ("max_services", "max_cves", "max_cve_results"):
        try:
            merged[key] = max(1, int(merged.get(key, 0) or 0))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_SS_CVE[key]
    return merged


def hebb_config() -> dict[str, Any]:
    """Return resolved LazyHebb zero-inference memory settings.

    Precedence: module fallback < YAML profile ``hebb`` < payload
    ``orchestrator.hebb``.

    Returns:
        Mapping with ``enabled``, ``max_memories`` and
        ``record_outcomes``.
    """
    merged = dict(FALLBACK_HEBB)
    merged.update(profile_config().get("hebb") or {})
    merged.update(_section().get("hebb") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["max_memories"] = max(1, min(12, int(merged.get("max_memories", 5) or 5)))
    merged["record_outcomes"] = bool(merged.get("record_outcomes", True))
    return merged


def emulation_config() -> dict[str, Any]:
    """Return resolved adversarial-emulation settings.

    Precedence: module fallback < YAML profile ``emulation`` < payload
    ``orchestrator.emulation``. One accessor feeds the CLI command set,
    the C2 blueprint and the auto_loop selector, so every surface reads
    the same knobs.

    Returns:
        Mapping with ``enabled``, ``auto_queue``, ``risk_ceiling``
        (``low|medium|high``), ``planner_llm_tiebreak``, ``operation_dir``,
        ``ttp_state_path`` and ``technique_requirements``.
    """
    merged = dict(FALLBACK_EMULATION)
    merged.update(profile_config().get("emulation") or {})
    merged.update(_section().get("emulation") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["auto_queue"] = bool(merged.get("auto_queue", True))
    ceiling = str(merged.get("risk_ceiling", "medium") or "medium").strip().lower()
    merged["risk_ceiling"] = ceiling if ceiling in ("low", "medium", "high") else "medium"
    merged["planner_llm_tiebreak"] = bool(merged.get("planner_llm_tiebreak", False))
    merged["operation_dir"] = str(merged.get("operation_dir", "") or "")
    merged["ttp_state_path"] = str(merged.get("ttp_state_path", "") or "")
    requirements = merged.get("technique_requirements")
    merged["technique_requirements"] = dict(requirements) if isinstance(requirements, dict) else {}
    return merged


def prompt_packs_config() -> dict[str, Any]:
    """Return resolved prompt-pack settings.

    Precedence: module fallback < YAML profile ``prompt_packs`` < payload
    ``orchestrator.prompt_packs``. Targets are absolute-ish paths (as
    given) that the C2 surface is allowed to manage; ``enabled`` gates
    the CLI/C2 surfaces, never the library itself.

    Returns:
        Mapping with ``enabled``, ``targets`` (list of paths),
        ``backup_suffix`` and ``legacy_signatures``.
    """
    merged = dict(FALLBACK_PROMPT_PACKS)
    merged.update(profile_config().get("prompt_packs") or {})
    merged.update(_section().get("prompt_packs") or {})
    merged["enabled"] = bool(merged.get("enabled", False))
    targets = merged.get("targets") or []
    if isinstance(targets, str):
        targets = targets.replace(",", "\n").splitlines()
    merged["targets"] = [str(item).strip() for item in targets if str(item).strip()]
    merged["backup_suffix"] = str(merged.get("backup_suffix", ".lazyown.bak") or ".lazyown.bak")
    signatures = merged.get("legacy_signatures") or []
    if isinstance(signatures, str):
        signatures = signatures.replace(",", "\n").splitlines()
    merged["legacy_signatures"] = [str(item) for item in signatures if str(item)]
    return merged


def campaign_config() -> dict[str, Any]:
    """Return resolved campaign timeline settings.

    Precedence: module fallback < YAML profile ``campaign`` < payload
    ``orchestrator.campaign``.

    Returns:
        Mapping with ``enabled``, ``tail_interval_sec``,
        ``max_events_per_tick``, ``retention_days``, ``decrypt_replay``,
        ``max_stream_clients``, ``stream_deadline_sec`` and
        ``recall_facts``.
    """
    merged = dict(FALLBACK_CAMPAIGN)
    merged.update(profile_config().get("campaign") or {})
    merged.update(_section().get("campaign") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["decrypt_replay"] = bool(merged.get("decrypt_replay", False))

    def _bounded(key: str, low: float, high: float, integer: bool) -> None:
        try:
            value = float(merged.get(key, FALLBACK_CAMPAIGN[key]))
        except (TypeError, ValueError):
            value = float(FALLBACK_CAMPAIGN[key])
        value = max(low, min(high, value))
        merged[key] = int(value) if integer else value

    _bounded("tail_interval_sec", 0.2, 10.0, False)
    _bounded("max_events_per_tick", 1, 5000, True)
    _bounded("retention_days", 1, 3650, True)
    _bounded("max_stream_clients", 1, 64, True)
    _bounded("stream_deadline_sec", 2, 1800, True)
    _bounded("recall_facts", 1, 16, True)
    return merged


def overlay_config() -> dict[str, list[str]]:
    """Return resolved external asset overlay settings.

    Precedence: module fallback < YAML profile ``overlays`` < payload
    ``orchestrator.overlays``. Relative paths are repository-rooted by
    the consumer.

    Returns:
        Mapping of ``addon_dirs``, ``playbook_dirs`` and
        ``verb_manifest_files`` to ordered string lists.
    """
    merged = {key: list(value) for key, value in FALLBACK_OVERLAYS.items()}
    for source in (profile_config().get("overlays") or {}, _section().get("overlays") or {}):
        if not isinstance(source, dict):
            continue
        for key in merged:
            if key in source:
                merged[key] = source[key]
    out: dict[str, list[str]] = {}
    for key, value in merged.items():
        if isinstance(value, str):
            value = [item for item in value.split(os.pathsep) if item.strip()]
        out[key] = [str(item).strip() for item in (value or []) if str(item or "").strip()]
    return out


def overlay_checksums() -> dict[str, str]:
    """Return SHA-256 digests pinning critical overlay files.

    Precedence: YAML profile ``overlays.checksums`` < payload
    ``orchestrator.overlays.checksums``. Files without an entry are not
    verified; a configured file must match or it is skipped by the
    consumer.

    Returns:
        Mapping of overlay path (as configured) to hex digest.
    """
    merged: dict[str, str] = {}
    for source in (profile_config().get("overlays") or {}, _section().get("overlays") or {}):
        if not isinstance(source, dict):
            continue
        checksums = source.get("checksums")
        if isinstance(checksums, dict):
            merged.update({str(key).strip(): str(value).strip() for key, value in checksums.items()})
    return {key: value for key, value in merged.items() if key and value}


def local_llm_config() -> dict[str, Any]:
    """Return resolved local-model settings.

    Precedence: module fallback < YAML profile ``local_llm`` < payload
    ``orchestrator.local_llm``.

    Returns:
        Mapping with ``slots`` (must match the server's ``-np``),
        ``prompt_chars`` (loop prompt cap), ``local_only`` and
        ``failover`` (``cloud|deterministic|none``).
    """
    merged = dict(FALLBACK_LOCAL_LLM)
    merged.update(profile_config().get("local_llm") or {})
    merged.update(_section().get("local_llm") or {})
    try:
        merged["slots"] = max(1, int(merged.get("slots", 1) or 1))
    except (TypeError, ValueError):
        merged["slots"] = FALLBACK_LOCAL_LLM["slots"]
    try:
        floor = max(1, int(merged.get("min_prompt_chars", _MIN_PROMPT_CHARS) or _MIN_PROMPT_CHARS))
    except (TypeError, ValueError):
        floor = _MIN_PROMPT_CHARS
    try:
        merged["prompt_chars"] = max(floor, int(merged.get("prompt_chars", 0) or 0))
    except (TypeError, ValueError):
        merged["prompt_chars"] = FALLBACK_LOCAL_LLM["prompt_chars"]
    merged["local_only"] = bool(merged.get("local_only", False))
    raw_failover = str(merged.get("failover", "cloud") or "cloud").strip().lower()
    if raw_failover not in ("cloud", "deterministic", "none"):
        raw_failover = "deterministic"
    if merged["local_only"]:
        raw_failover = "deterministic"
    merged["failover"] = raw_failover
    return merged


def set_local_llm(patch: dict[str, Any]) -> dict[str, Any]:
    """Persist a validated local-model profile patch.

    Args:
        patch: Mapping of editable local-LLM keys to values.

    Returns:
        The resolved local-LLM profile mapping after the write.

    Raises:
        ValueError, KeyError: Forwarded from the profile validator.
    """
    from modules.local_llm_profile import normalize_patch

    clean = normalize_patch(patch)
    if clean:
        payload = _payload()
        section = dict(payload.get("orchestrator") or {})
        local = dict(section.get("local_llm") or {})
        local.update(clean)
        section["local_llm"] = local
        payload["orchestrator"] = section
        _save(payload)
    return local_llm_config()


def chains_config() -> dict[str, Any]:
    """Return resolved chain-directory settings.

    Precedence: module fallback < YAML profile ``chains`` < payload
    ``orchestrator.chains``.

    Returns:
        Mapping with ``extra_dirs`` (ordered read-only chain directories).
    """
    merged = dict(FALLBACK_CHAINS)
    merged.update(profile_config().get("chains") or {})
    merged.update(_section().get("chains") or {})
    raw = merged.get("extra_dirs") or []
    if isinstance(raw, str):
        raw = [item for item in raw.split(os.pathsep) if item.strip()]
    merged["extra_dirs"] = [str(item).strip() for item in raw if str(item or "").strip()]
    return merged


def beaconing_config() -> dict[str, Any]:
    """Return resolved beaconing defaults and YAML catalogue path.

    Precedence: module fallback < ``config/orchestrator.yaml``
    ``beaconing`` section < payload ``orchestrator.beaconing``. The
    catalogue is the single YAML home for every beacon family and the
    unified LazyBeacon/2 protocol; legacy fallback is always disabled in
    the resolved view so a stale payload cannot downgrade cryptography.

    Returns:
        Mapping with ``enabled``, ``catalogue`` (absolute path),
        ``default_beacon``, ``protocol``, ``allow_legacy_fallback``,
        ``auto_loop_require_full_itinerary`` and ``mutation_enabled``.
    """
    merged = dict(FALLBACK_BEACONING)
    document = _read_yaml() or {}
    if isinstance(document.get("beaconing"), dict):
        merged.update(document["beaconing"])
    merged.update(_section().get("beaconing") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    catalogue = str(merged.get("catalogue", "") or "").strip() or FALLBACK_BEACONING["catalogue"]
    catalogue_path = Path(catalogue)
    if not catalogue_path.is_absolute():
        catalogue_path = BASE_DIR / catalogue_path
    merged["catalogue"] = str(catalogue_path)
    merged["default_beacon"] = str(merged.get("default_beacon", "") or "go_linux").strip()
    protocol = str(merged.get("protocol", "") or "hybrid_pq").strip()
    merged["protocol"] = "hybrid_pq" if protocol in ("hybrid_pq", "lazybeacon/2") else "hybrid_pq"
    merged["allow_legacy_fallback"] = False
    merged["auto_loop_require_full_itinerary"] = bool(merged.get("auto_loop_require_full_itinerary", True))
    merged["mutation_enabled"] = bool(merged.get("mutation_enabled", True))
    return merged


def set_beaconing(patch: dict[str, Any]) -> dict[str, Any]:
    """Persist an operator-supplied ``orchestrator.beaconing`` patch.

    Args:
        patch: Mapping of beaconing defaults to merge into payload.json.

    Returns:
        The resolved beaconing config after the write.
    """
    section = dict(_payload().get("orchestrator") or {})
    current = dict(section.get("beaconing") or {})
    for key, value in (patch or {}).items():
        if value is not None:
            current[str(key)] = value
    current["allow_legacy_fallback"] = False
    section["beaconing"] = current
    payload = _payload()
    payload["orchestrator"] = section
    _save(payload)
    return beaconing_config()


def reference_corpus_config() -> dict[str, Any]:
    """Return resolved reference-corpus settings.

    Precedence: module fallback < YAML profile ``reference_corpus`` <
    payload ``orchestrator.reference_corpus``. The corpus root defaults to
    the configured gym storage path plus the ``reference-corpus`` child,
    so the operator's existing heavy-asset location is reused without
    changing it.

    Returns:
        Mapping with ``enabled``, ``root``, ``calibration_weight``,
        ``prior_weight``, ``lessons_in_prompt``, ``batch_prompt_chars``
        and ``pseudonymize``.
    """
    merged = dict(FALLBACK_REFERENCE_CORPUS)
    merged.update(profile_config().get("reference_corpus") or {})
    merged.update(_section().get("reference_corpus") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["root"] = str(merged.get("root", "") or "").strip()
    merged["lessons_in_prompt"] = bool(merged.get("lessons_in_prompt", False))
    try:
        lessons_settings = loop_intel_config("lessons")
        if lessons_settings.get("enabled", True) and str(lessons_settings.get("mode", "")).lower() == "inject":
            merged["lessons_in_prompt"] = True
    except Exception:
        pass
    merged["pseudonymize"] = bool(merged.get("pseudonymize", True))
    for key in ("calibration_weight", "prior_weight"):
        try:
            merged[key] = max(0.0, min(1.0, float(merged.get(key, 0.0) or 0.0)))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_REFERENCE_CORPUS[key]
    try:
        merged["batch_prompt_chars"] = max(_MIN_PROMPT_CHARS, int(merged.get("batch_prompt_chars", 0) or 0))
    except (TypeError, ValueError):
        merged["batch_prompt_chars"] = FALLBACK_REFERENCE_CORPUS["batch_prompt_chars"]
    return merged


def capabilities_config() -> dict[str, Any]:
    """Return resolved capability-proof settings.

    Precedence: module fallback < YAML profile ``capabilities`` < payload
    ``orchestrator.capabilities``.

    Returns:
        Mapping with ``enabled``, ``require_declaration``, ``matrix_path``,
        ``extra_permissions`` and ``extra_evidence``.
    """
    merged = dict(FALLBACK_CAPABILITIES)
    merged.update(profile_config().get("capabilities") or {})
    merged.update(_section().get("capabilities") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["require_declaration"] = bool(merged.get("require_declaration", False))
    merged["matrix_path"] = str(merged.get("matrix_path", "") or "").strip()
    for key in ("extra_permissions", "extra_evidence"):
        raw = merged.get(key) or []
        if isinstance(raw, str):
            raw = [item for item in raw.replace(",", " ").split() if item]
        merged[key] = [str(item).strip() for item in raw if str(item or "").strip()]
    return merged


def edr_config() -> dict[str, Any]:
    """Return resolved EDR-selection settings for the stealth layer.

    Precedence: module fallback < YAML profile ``edr`` < payload
    ``orchestrator.edr``.

    Returns:
        Mapping with ``active`` (catalogue key from ``edrs/``) and
        ``manager_host`` (default enrolment IP for guest agents).
    """
    merged = dict(FALLBACK_EDR)
    merged.update(profile_config().get("edr") or {})
    merged.update(_section().get("edr") or {})
    merged["active"] = str(merged.get("active", "") or "").strip().lower()
    merged["manager_host"] = str(merged.get("manager_host", "") or "").strip()
    return merged


def set_edr(active: str | None = None, manager_host: str | None = None) -> dict[str, Any]:
    """Persist the active EDR profile and/or manager host in payload.json.

    Args:
        active: Catalogue key from ``edrs/``; ``None`` leaves it untouched.
        manager_host: Default enrolment host; ``None`` leaves it untouched.

    Returns:
        The resolved EDR config after the write.
    """
    section = dict(_payload().get("orchestrator") or {})
    edr = dict(section.get("edr") or {})
    if active is not None:
        edr["active"] = str(active or "").strip().lower()
    if manager_host is not None:
        edr["manager_host"] = str(manager_host or "").strip()
    section["edr"] = edr
    payload = _payload()
    payload["orchestrator"] = section
    _save(payload)
    return edr_config()


def worker_comms_config() -> dict[str, Any]:
    """Return resolved worker-communication settings.

    Controls whether loop workers read the SQLite message board
    (footholds, notes, intel published by sibling workers) into their
    prompt context.

    Returns:
        Mapping with ``enabled``, ``max_messages`` and
        ``cross_task_only``.
    """
    merged = dict(FALLBACK_WORKER_COMMS)
    merged.update(profile_config().get("worker_comms") or {})
    merged.update(_section().get("worker_comms") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["cross_task_only"] = bool(merged.get("cross_task_only", True))
    try:
        merged["max_messages"] = max(1, int(merged.get("max_messages", 0) or 0))
    except (TypeError, ValueError):
        merged["max_messages"] = FALLBACK_WORKER_COMMS["max_messages"]
    return merged


def decoy_config() -> dict[str, Any]:
    """Return resolved C2 decoy (honeypot page) settings.

    Precedence: module fallback < YAML profile ``decoy`` < payload
    ``orchestrator.decoy``. The legacy top-level payload keys
    (``c2_decoy_mode``, ``c2_operator_ip_allowlist``) win over everything
    so existing deployments keep their explicit choice.

    Returns:
        Mapping with ``mode`` (``off|page|deny``) and
        ``operator_allowlist`` (CSV of operator IPs).
    """
    merged = dict(FALLBACK_DECOY)
    merged.update(profile_config().get("decoy") or {})
    merged.update(_section().get("decoy") or {})
    payload = _payload()
    legacy_mode = str(payload.get("c2_decoy_mode", "") or "").strip().lower()
    if legacy_mode in DECOY_MODES:
        merged["mode"] = legacy_mode
    legacy_allowlist = str(payload.get("c2_operator_ip_allowlist", "") or "").strip()
    if legacy_allowlist:
        merged["operator_allowlist"] = legacy_allowlist
    mode = str(merged.get("mode", "") or "").strip().lower()
    merged["mode"] = mode if mode in DECOY_MODES else FALLBACK_DECOY["mode"]
    return merged


def _split_backend_target(target: str) -> tuple[str, int]:
    """Split one ``host:port`` backend target, bracket-aware for IPv6.

    Args:
        target: ``host:port`` or ``[v6-literal]:port`` string.

    Returns:
        ``(host, port)`` or ``("", 0)`` when unparseable.
    """
    text = str(target or "").strip()
    if text.startswith("["):
        host, _, port_text = text.partition("]:")
        host = host.lstrip("[").strip()
    else:
        host, _, port_text = text.rpartition(":")
        host = host.strip()
    try:
        return host, int(port_text)
    except (TypeError, ValueError):
        return "", 0


def _normalize_masquerade_proxy(raw: dict) -> dict[str, Any]:
    """Normalize one raw masquerade ``proxy`` sub-mapping.

    Args:
        raw: Raw proxy mapping from any precedence source.

    Returns:
        The normalized proxy mapping (bools, bounded numbers, integer
        port lists and parsed backends).
    """
    proxy = copy.deepcopy(FALLBACK_MASQUERADE["proxy"])
    if isinstance(raw, dict):
        proxy.update(raw)
    proxy["enabled"] = bool(proxy.get("enabled", False))
    proxy["bind"] = str(proxy.get("bind", "") or "").strip()
    proxy["operator_allowlist"] = str(proxy.get("operator_allowlist", "") or "").strip()
    try:
        proxy["tarpit_ms"] = max(0, int(proxy.get("tarpit_ms", 0) or 0))
    except (TypeError, ValueError):
        proxy["tarpit_ms"] = FALLBACK_MASQUERADE["proxy"]["tarpit_ms"]
    try:
        proxy["read_timeout_sec"] = min(30.0, max(0.5, float(proxy.get("read_timeout_sec", 0.0) or 0.0)))
    except (TypeError, ValueError):
        proxy["read_timeout_sec"] = FALLBACK_MASQUERADE["proxy"]["read_timeout_sec"]
    for key in ("ports", "tls_ports"):
        raw_ports = proxy.get(key) or []
        if isinstance(raw_ports, str):
            raw_ports = raw_ports.replace(",", " ").split()
        cleaned: list[int] = []
        for entry in raw_ports:
            try:
                port = int(entry)
            except (TypeError, ValueError):
                continue
            if 1 <= port <= 65535 and port not in cleaned:
                cleaned.append(port)
        proxy[key] = sorted(cleaned)
    backends: dict[int, tuple[str, int]] = {}
    for key, target in (proxy.get("backends") or {}).items():
        try:
            listen_port = int(key)
        except (TypeError, ValueError):
            continue
        host, backend_port = _split_backend_target(str(target or ""))
        if host and 1 <= listen_port <= 65535 and 1 <= backend_port <= 65535:
            backends[listen_port] = (host, backend_port)
    proxy["backends"] = {
        str(listen_port): [backend_host, backend_port]
        for listen_port, (backend_host, backend_port) in sorted(backends.items())
    }
    for sub_key, numeric_keys in (
        ("decoy_api", ("latency_ms",)),
        ("tarpit_maze", ("links_per_page", "page_delay_ms")),
    ):
        sub = proxy.get(sub_key)
        sub = dict(sub) if isinstance(sub, dict) else dict(FALLBACK_MASQUERADE["proxy"][sub_key])
        sub["enabled"] = bool(sub.get("enabled", False))
        for numeric in numeric_keys:
            try:
                sub[numeric] = max(0, int(sub.get(numeric, 0) or 0))
            except (TypeError, ValueError):
                sub[numeric] = FALLBACK_MASQUERADE["proxy"][sub_key][numeric]
        proxy[sub_key] = sub
    return proxy


def masquerade_config() -> dict[str, Any]:
    """Return resolved masquerade (fake-stack shield) settings.

    Precedence: module fallback < YAML profile ``masquerade`` < payload
    ``orchestrator.masquerade``. The ``profile`` key selects one stack
    disguise from :data:`core.masquerade_profiles.MASQUERADE_PROFILES`;
    unknown names fall back to the module default so a typo can never
    strip the shield. The ``proxy`` sub-mapping drives the machine-wide
    sinkhole/reverse proxy (``modules.masquerade_proxy``).

    Returns:
        Mapping with ``enabled``, ``profile`` and the normalized
        ``proxy`` sub-mapping.
    """
    from core.masquerade_profiles import MASQUERADE_PROFILES

    known_profiles = tuple(MASQUERADE_PROFILES)
    default_profile = FALLBACK_MASQUERADE["profile"]
    merged = copy.deepcopy(FALLBACK_MASQUERADE)
    profile_section = profile_config().get("masquerade") or {}
    merged.update(profile_section)
    merged.update(_section().get("masquerade") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    wanted = str(merged.get("profile", "") or "").strip().lower()
    merged["profile"] = wanted if wanted in known_profiles else default_profile
    proxy_raw: dict[str, Any] = {}
    for source in (profile_section.get("proxy") or {}, (_section().get("masquerade") or {}).get("proxy") or {}):
        if isinstance(source, dict):
            proxy_raw.update(source)
    merged["proxy"] = _normalize_masquerade_proxy(proxy_raw)
    return merged


def behavior_check_config() -> dict[str, Any]:
    """Return resolved behavioral service-identification settings.

    The loop must not trust banners alone: when enabled, service rows
    gain a behavioral double-check verdict (header order, error status
    behavior, TLS traits) before a banner-to-CVE shortcut is trusted.
    Precedence: module fallback < YAML profile ``behavior_check`` <
    payload ``orchestrator.behavior_check``.

    Returns:
        Mapping with ``enabled``, ``timeout_sec``, ``max_services`` and
        ``probe_tls``.
    """
    merged = dict(FALLBACK_BEHAVIOR_CHECK)
    merged.update(profile_config().get("behavior_check") or {})
    merged.update(_section().get("behavior_check") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    merged["probe_tls"] = bool(merged.get("probe_tls", True))
    for key in ("timeout_sec",):
        try:
            merged[key] = min(10.0, max(0.5, float(merged.get(key, 0.0) or 0.0)))
        except (TypeError, ValueError):
            merged[key] = FALLBACK_BEHAVIOR_CHECK[key]
    try:
        merged["max_services"] = max(1, int(merged.get("max_services", 0) or 0))
    except (TypeError, ValueError):
        merged["max_services"] = FALLBACK_BEHAVIOR_CHECK["max_services"]
    return merged


def deception_config() -> dict[str, Any]:
    """Return resolved deception-alert escalation settings.

    Every honeytoken touch, decoy hit or tarpit entry escalates through
    :mod:`modules.deception_alerts` as a possible live intrusion. The
    ``notify_channels`` list selects operator C2 channels
    (telegram/discord/slack) that also receive the alert.

    Returns:
        Mapping with ``enabled``, ``cooldown_sec`` and
        ``notify_channels``.
    """
    merged = copy.deepcopy(FALLBACK_DECEPTION)
    merged.update(profile_config().get("deception") or {})
    merged.update(_section().get("deception") or {})
    merged["enabled"] = bool(merged.get("enabled", True))
    try:
        merged["cooldown_sec"] = max(1.0, min(600.0, float(merged.get("cooldown_sec", 0.0) or 0.0)))
    except (TypeError, ValueError):
        merged["cooldown_sec"] = FALLBACK_DECEPTION["cooldown_sec"]
    channels = merged.get("notify_channels") or []
    merged["notify_channels"] = [str(name).strip().lower() for name in channels if str(name).strip()]
    return merged


def honeytokens_config() -> dict[str, Any]:
    """Return resolved honeytoken (fake-credential tripwire) settings.

    Returns:
        Mapping with ``enabled`` (default False: planting files is an
        explicit operator decision), ``kinds`` (which token kinds to
        plant), ``root`` (planting root override, empty means the
        operator home) and ``watch`` (live file-access alerting).
    """
    merged = copy.deepcopy(FALLBACK_HONEYTOKENS)
    merged.update(profile_config().get("honeytokens") or {})
    merged.update(_section().get("honeytokens") or {})
    merged["enabled"] = bool(merged.get("enabled", False))
    merged["watch"] = bool(merged.get("watch", True))
    merged["root"] = str(merged.get("root", "") or "").strip()
    merged["canary_url"] = str(merged.get("canary_url", "") or "").strip()
    kinds = merged.get("kinds") or []
    if isinstance(kinds, str):
        kinds = kinds.replace(",", " ").split()
    try:
        from modules.honeytokens import TOKEN_KINDS
    except ImportError:
        known = None
    else:
        known = set(TOKEN_KINDS)
    cleaned = []
    for kind in kinds:
        text = str(kind).strip().lower()
        if text and (known is None or text in known) and text not in cleaned:
            cleaned.append(text)
    merged["kinds"] = cleaned or list(FALLBACK_HONEYTOKENS["kinds"])
    return merged


def mrhyde_config() -> dict[str, Any]:
    """Return resolved Mr Hyde campaign-hider settings.

    Mr Hyde is the ring-3 (LD_PRELOAD) rootkit installed on a beaconed
    Linux host so campaign processes and artifacts disappear from local
    introspection. It is an explicit operator decision: disabled by
    default.

    Returns:
        Mapping with ``enabled`` (install the hider once per beacon).
    """
    merged = copy.deepcopy(FALLBACK_MRHYDE)
    merged.update(profile_config().get("mrhyde") or {})
    merged.update(_section().get("mrhyde") or {})
    merged["enabled"] = bool(merged.get("enabled", False))
    return merged


def engagement_mode() -> str:
    """Return the active engagement mode (pentest | redteam | ctf).

    Precedence: payload ``orchestrator.mode`` < YAML profile ``mode`` <
    module fallback. Unknown names fall back to the module default so a
    typo can never switch the loop into unrestricted deep compromise.

    Returns:
        One mode string from :data:`ENGAGEMENT_MODES`.
    """
    candidates = (str(_section().get("mode", "") or ""), str(profile_config().get("mode", "") or ""))
    for candidate in candidates:
        known = str(candidate or "").strip().lower()
        if known in ENGAGEMENT_MODES:
            return known
    return FALLBACK_MODE


def set_engagement_mode(mode: str) -> str:
    """Persist the engagement mode in the payload.

    Args:
        mode: One of :data:`ENGAGEMENT_MODES`.

    Returns:
        The persisted mode string.

    Raises:
        KeyError: Unknown mode name.
    """
    known = str(mode or "").strip().lower()
    if known not in ENGAGEMENT_MODES:
        raise KeyError(f"unknown engagement mode: {mode!r}")
    payload = _payload()
    section = dict(payload.get("orchestrator") or {})
    section["mode"] = known
    payload["orchestrator"] = section
    _save(payload)
    return known


def chain_defaults() -> dict:
    """Return the default chain and playbook for the active profile."""
    profile = profile_config()
    return {
        "chain": str(profile.get("chain", "apt_chain") or "apt_chain"),
        "playbook": str(profile.get("playbook", "rocke") or "rocke"),
    }


def sinks() -> dict:
    """Return outcome sink toggles for the active profile plus payload overrides."""
    merged = dict(FALLBACK_SINKS)
    merged.update({key: bool(value) for key, value in (profile_config().get("sinks") or {}).items()})
    overrides = dict(_section().get("sinks") or {})
    if "attack_graph" not in overrides and "asset_graph" in overrides:
        overrides["attack_graph"] = overrides["asset_graph"]
    merged.update({key: bool(value) for key, value in overrides.items() if key in merged})
    return merged


def selectors() -> dict:
    """Return action-selector toggles from the payload orchestrator section.

    The unified autonomous loop consults one shared selector cascade
    (``modules/selection``). Operators administer which strategies may fire
    here: ``orchestrator.selectors.<name> = false`` disables one. Unknown or
    absent names default to enabled so a new selector is live without config.
    """
    return {str(key): bool(value) for key, value in (_section().get("selectors") or {}).items()}


def selector_enabled(name: str) -> bool:
    """Return whether one shared selector may fire (unknown = enabled)."""
    return bool(selectors().get(str(name), True))


def set_selector(name: str, enabled: bool) -> dict:
    """Persist the enabled flag of one shared selector and return the toggles."""
    payload = _payload()
    section = payload.setdefault("orchestrator", {})
    toggles = section.setdefault("selectors", {})
    toggles[str(name)] = bool(enabled)
    _save(payload)
    return selectors()


FALLBACK_CONFIRM_DESTRUCTIVE = True
_TRUTHY_VALUES = frozenset({"true", "1", "yes", "on"})
_FALSY_VALUES = frozenset({"false", "0", "no", "off"})


def _coerce_bool(value: Any) -> bool | None:
    """Normalize a boolean-like config value; returns None when unknown."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUTHY_VALUES:
            return True
        if lowered in _FALSY_VALUES:
            return False
    return None


def confirm_destructive() -> bool:
    """Return whether destructive loop commands require confirmation.

    Precedence: payload ``orchestrator.confirm_destructive`` >
    YAML profile ``confirm_destructive`` > :data:`FALLBACK_CONFIRM_DESTRUCTIVE`
    (True).

    Returns:
        True when confirmation is required (default), False to bypass it.
    """
    for candidate in (_section().get("confirm_destructive"), profile_config().get("confirm_destructive")):
        resolved = _coerce_bool(candidate)
        if resolved is not None:
            return resolved
    return FALLBACK_CONFIRM_DESTRUCTIVE


def set_confirm_destructive(enabled: bool) -> bool:
    """Persist the confirm-destructive toggle in the payload.

    Args:
        enabled: True requires confirmation, False bypasses it for
            destructive commands that reach the confirmation stage.

    Returns:
        The effective toggle value.
    """
    payload = _payload()
    section = payload.setdefault("orchestrator", {})
    section["confirm_destructive"] = bool(enabled)
    _save(payload)
    return confirm_destructive()


def stages() -> dict[str, dict]:
    """Merged stage view: enabled flag, label, firing condition and params."""
    with _CACHE_LOCK:
        cached = _CACHE["stages"]
        fresh = cached is not None and (time.monotonic() - float(_CACHE["at"])) < CACHE_TTL_SEC
    if fresh:
        return cached
    profile = profile_config()
    overrides = dict(_section().get("stages") or {})
    document_stages = dict(_read_yaml().get("stages") or {})
    merged: dict[str, dict] = {}
    for name, base in (profile.get("stages") or FALLBACK_STAGES).items():
        entry = _merge_stage(FALLBACK_STAGES.get(name, {}), document_stages.get(name, {}))
        entry = _merge_stage(entry, base)
        raw_override = overrides.get(name) or {}
        if isinstance(raw_override, dict):
            if raw_override.get("enabled") is not None:
                entry["enabled"] = bool(raw_override["enabled"])
            if isinstance(raw_override.get("params"), dict):
                entry.setdefault("params", {}).update(raw_override["params"])
        entry["name"] = name
        entry["default"] = bool((profile.get("stages") or {}).get(name, {}).get("enabled", entry["enabled"]))
        merged[name] = entry
    for name, base in FALLBACK_STAGES.items():
        if name not in merged:
            entry = _merge_stage(base, document_stages.get(name, {}))
            entry["name"] = name
            entry["default"] = bool(entry["enabled"])
            merged[name] = entry
    with _CACHE_LOCK:
        _CACHE["stages"] = merged
        _CACHE["at"] = time.monotonic()
    return merged


def stage_enabled(name: str) -> bool:
    """Return whether one pipeline stage is enabled (unknown = enabled)."""
    stage = stages().get(str(name))
    return bool(stage["enabled"]) if stage else True


def stage_params(name: str) -> dict:
    """Return the resolved parameter mapping of one stage."""
    return dict((stages().get(str(name)) or {}).get("params") or {})


def set_stage(name: str, enabled: bool) -> dict:
    """Persist the enabled flag of one stage.

    Args:
        name: Stage identifier from the active profile.
        enabled: New flag.

    Returns:
        The updated merged stage view for that stage.

    Raises:
        KeyError: Unknown stage name.
    """
    if name not in stages():
        raise KeyError(f"unknown stage: {name}")
    payload = _payload()
    section = dict(payload.get("orchestrator") or {})
    stage_overrides = dict(section.get("stages") or {})
    stage_overrides[name] = {"enabled": bool(enabled)}
    section["stages"] = stage_overrides
    payload["orchestrator"] = section
    _save(payload)
    return stages()[name]


def effective_verbs() -> list[dict]:
    """Merged auto-verb view: built-ins plus operator overrides, additions and catalog."""
    with _CACHE_LOCK:
        cached = _CACHE["verbs"]
        fresh = cached is not None and (time.monotonic() - float(_CACHE["at"])) < CACHE_TTL_SEC
    if fresh:
        return [dict(entry) for entry in cached]
    try:
        from modules.auto_registry import AUTO_VERBS
    except ImportError:
        AUTO_VERBS = ()
    overrides = dict(_section().get("auto_verbs") or {})
    try:
        from modules.verb_catalog import entries as catalog_entries

        catalog_table = catalog_entries()
    except Exception:
        catalog_table = {}
    merged: list[dict] = []
    seen: set[str] = set()
    for spec in AUTO_VERBS:
        raw = dict(overrides.get(spec.verb) or {})
        stored = dict(catalog_table.get(spec.verb) or {})
        merged.append(
            {
                "name": spec.verb,
                "enabled": bool(raw.get("enabled", stored.get("enabled", True))),
                "phases": list(raw.get("phases", spec.phases) or []),
                "keywords": list(raw.get("keywords", spec.keywords) or []),
                "needs_target": bool(raw.get("needs_target", spec.needs_target)),
                "extra_args": str(raw.get("extra_args", spec.extra_args) or ""),
                "description": str(raw.get("description", spec.description) or stored.get("description") or ""),
                "os": str(raw.get("os", getattr(spec, "os", "any") or "any") or "any"),
                "source": "builtin",
            }
        )
        seen.add(spec.verb)
    for verb, raw in overrides.items():
        if verb in seen or not isinstance(raw, dict):
            continue
        if not raw.get("custom"):
            continue
        merged.append(
            {
                "name": verb,
                "enabled": bool(raw.get("enabled", True)),
                "phases": list(raw.get("phases") or []),
                "keywords": list(raw.get("keywords") or []),
                "needs_target": bool(raw.get("needs_target", True)),
                "extra_args": str(raw.get("extra_args") or ""),
                "description": str(raw.get("description") or ""),
                "source": "custom",
            }
        )
        seen.add(verb)
    merged.extend(_catalog_verbs(seen, overrides, catalog_table))
    with _CACHE_LOCK:
        _CACHE["verbs"] = merged
        _CACHE["at"] = time.monotonic()
    return [dict(entry) for entry in merged]


def _catalog_verbs(seen: set[str], overrides: dict, table: dict | None = None) -> list[dict]:
    """Append catalog CLI verbs not already covered by built-ins or overrides.

    Args:
        seen: Verb names already present in the merged view.
        overrides: Payload overrides that win over catalog state.

    Returns:
        Catalog entries shaped like the merged verb view.
    """
    if table is None:
        try:
            from modules.verb_catalog import entries as catalog_entries
        except ImportError:
            return []
        table = catalog_entries()
    out: list[dict] = []
    for name, stored in sorted(table.items()):
        if name in seen:
            continue
        raw = dict(overrides.get(name) or {})
        out.append(
            {
                "name": name,
                "enabled": bool(raw.get("enabled", stored.get("enabled", False))),
                "phases": list(raw.get("phases", [stored.get("phase", "")] if stored.get("phase") else [])),
                "keywords": list(raw.get("keywords") or []),
                "needs_target": bool(raw.get("needs_target", True)),
                "extra_args": str(raw.get("extra_args") or ""),
                "description": str(raw.get("description") or stored.get("description") or ""),
                "source": "catalog",
            }
        )
        seen.add(name)
    return out


def verb_config(name: str) -> dict | None:
    """Return the merged configuration of one auto verb, or None."""
    wanted = str(name or "").strip()
    for entry in effective_verbs():
        if entry["name"] == wanted:
            return entry
    return None


def verb_enabled(name: str) -> bool:
    """Return whether one auto verb may be proposed or executed."""
    entry = verb_config(name)
    return bool(entry and entry["enabled"])


def upsert_verb(
    name: str,
    *,
    enabled: bool | None = None,
    keywords: list[str] | None = None,
    phases: list[str] | None = None,
    needs_target: bool | None = None,
    extra_args: str | None = None,
    description: str | None = None,
    custom: bool = False,
) -> dict:
    """Create or update one auto-verb override in the payload.

    Args:
        name: Verb (must match an existing shell command when custom).
        enabled: New enabled flag.
        keywords: Intent/goal signals selecting the verb.
        phases: Kill-chain phases the verb serves.
        needs_target: Whether the built line carries the loop target.
        extra_args: Fixed tail args appended after the target.
        description: Operator-facing note.
        custom: Mark as a new operator-defined verb.

    Returns:
        The merged entry after persisting.

    Raises:
        ValueError: Empty verb name.
    """
    clean = str(name or "").strip()
    if not clean:
        raise ValueError("verb name is required")
    payload = _payload()
    section = dict(payload.get("orchestrator") or {})
    overrides = dict(section.get("auto_verbs") or {})
    entry = dict(overrides.get(clean) or {})
    if custom:
        entry["custom"] = True
    if enabled is not None:
        entry["enabled"] = bool(enabled)
    if keywords is not None:
        entry["keywords"] = [str(word).strip() for word in keywords if str(word).strip()]
    if phases is not None:
        entry["phases"] = [str(phase).strip() for phase in phases if str(phase).strip()]
    if needs_target is not None:
        entry["needs_target"] = bool(needs_target)
    if extra_args is not None:
        entry["extra_args"] = str(extra_args)
    if description is not None:
        entry["description"] = str(description)
    overrides[clean] = entry
    section["auto_verbs"] = overrides
    payload["orchestrator"] = section
    _save(payload)
    return verb_config(clean) or {"name": clean, "enabled": False, "source": "override"}


def remove_verb(name: str) -> bool:
    """Remove a custom verb, or disable a built-in one."""
    clean = str(name or "").strip()
    payload = _payload()
    section = dict(payload.get("orchestrator") or {})
    overrides = dict(section.get("auto_verbs") or {})
    raw = overrides.get(clean)
    if raw is None:
        entry = verb_config(clean)
        if entry is None or entry["source"] != "builtin":
            return False
        return upsert_verb(clean, enabled=False)["enabled"] is False
    if raw.get("custom"):
        overrides.pop(clean, None)
        section["auto_verbs"] = overrides
        payload["orchestrator"] = section
        _save(payload)
        return True
    return upsert_verb(clean, enabled=False)["enabled"] is False


def reset() -> None:
    """Drop every orchestrator override (back to YAML defaults)."""
    payload = _payload()
    payload.pop("orchestrator", None)
    _save(payload)


def validate_config(data: Any) -> list[str]:
    """Validate one raw orchestration mapping.

    Args:
        data: Parsed YAML document.

    Returns:
        Human-readable errors; an empty list means the document is valid.
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["document must be a mapping"]
    version = data.get("version")
    if isinstance(version, bool) or version != 1:
        errors.append(f"unsupported version: {version!r}")
    stages = data.get("stages", {})
    if stages is not None and not isinstance(stages, dict):
        errors.append("stages must be a mapping")
        stages = {}
    for name, stage in (stages or {}).items():
        if not isinstance(stage, dict):
            errors.append(f"stage {name} must be a mapping")
            continue
        if "enabled" in stage and not isinstance(stage["enabled"], bool):
            errors.append(f"stage {name} enabled must be a boolean")
        if "label" in stage and not isinstance(stage["label"], str):
            errors.append(f"stage {name} label must be a string")
        if "fires_when" in stage and not isinstance(stage["fires_when"], str):
            errors.append(f"stage {name} fires_when must be a string")
        if "params" in stage and not isinstance(stage["params"], dict):
            errors.append(f"stage {name} params must be a mapping")
    profiles = data.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        errors.append("profiles must be a non-empty mapping")
        return errors
    default = str(data.get("default_profile", "") or "")
    if default and default not in profiles:
        errors.append(f"default_profile {default!r} is not declared")
    known_stages = set(stages or {})
    for name, profile in profiles.items():
        if not isinstance(profile, dict):
            errors.append(f"profile {name} must be a mapping")
            continue
        parent = str(profile.get("extends", "") or "")
        if parent and parent not in profiles:
            errors.append(f"profile {name} extends unknown profile {parent!r}")
        for key in ("limits", "budget", "sinks", "findings", "progress", "pacing", "environment", "loop_intel"):
            if key in profile and not isinstance(profile[key], dict):
                errors.append(f"profile {name} {key} must be a mapping")
        for key in (
            "termination",
            "leases",
            "boundary",
            "evidence",
            "ss_cve",
            "worker_comms",
            "decoy",
            "masquerade",
            "behavior_check",
            "deception",
            "honeytokens",
            "edr",
            "reference_corpus",
            "chains",
            "local_llm",
            "overlays",
            "lazymode",
        ):
            if key in profile and not isinstance(profile[key], dict):
                errors.append(f"profile {name} {key} must be a mapping")
        lazymode = profile.get("lazymode") or {}
        if (
            isinstance(lazymode, dict)
            and "creds_in_prompt" in lazymode
            and not isinstance(lazymode["creds_in_prompt"], bool)
        ):
            errors.append(f"profile {name} lazymode creds_in_prompt must be a boolean")
        planner = profile.get("planner") or {}
        if (
            isinstance(planner, dict)
            and "bridge_enabled" in planner
            and not isinstance(planner["bridge_enabled"], bool)
        ):
            errors.append(f"profile {name} planner bridge_enabled must be a boolean")
        environment_values = profile.get("environment") or {}
        if isinstance(environment_values, dict):
            for key in environment_values:
                if key not in FALLBACK_ENVIRONMENT:
                    errors.append(f"profile {name} environment has unknown key {key!r}")
            for key in _ENVIRONMENT_BOOL_KEYS:
                if key in environment_values and not isinstance(environment_values[key], bool):
                    errors.append(f"profile {name} environment {key} must be a boolean")
            install_path = environment_values.get("AD_LAB_INSTALL_PATH")
            if install_path is not None and (
                not isinstance(install_path, str) or not install_path.strip() or "\x00" in install_path
            ):
                errors.append(f"profile {name} environment AD_LAB_INSTALL_PATH must be a non-empty path")
            gym_path = environment_values.get("GYM_INSTALL_PATH")
            if gym_path is not None and (not isinstance(gym_path, str) or not gym_path.strip() or "\x00" in gym_path):
                errors.append(f"profile {name} environment GYM_INSTALL_PATH must be a non-empty path")
        termination = profile.get("termination") or {}
        if isinstance(termination, dict):
            tmode = str(termination.get("mode", "") or "")
            if tmode and tmode not in TERMINATION_MODES:
                errors.append(
                    f"profile {name} termination mode must be one of {'/'.join(TERMINATION_MODES)} (got {tmode!r})"
                )
            for key in ("max_tokens_per_task", "max_tokens_per_intent", "wrapup_reserve_tokens"):
                if key in termination and (
                    isinstance(termination[key], bool)
                    or not isinstance(termination[key], (int, float))
                    or termination[key] < 0
                ):
                    errors.append(f"profile {name} termination {key} must be a non-negative number")
            if "wrapup_reserve_pct" in termination and (
                isinstance(termination["wrapup_reserve_pct"], bool)
                or not isinstance(termination["wrapup_reserve_pct"], (int, float))
                or not 0 <= termination["wrapup_reserve_pct"] <= 50
            ):
                errors.append(f"profile {name} termination wrapup_reserve_pct must be a number in [0, 50]")
        leases = profile.get("leases") or {}
        if isinstance(leases, dict):
            if "enabled" in leases and not isinstance(leases["enabled"], bool):
                errors.append(f"profile {name} leases enabled must be a boolean")
            for key in ("ttl_sec", "heartbeat_sec"):
                if key in leases and (
                    isinstance(leases[key], bool) or not isinstance(leases[key], (int, float)) or leases[key] <= 0
                ):
                    errors.append(f"profile {name} leases {key} must be a positive number")
        boundary = profile.get("boundary") or {}
        if isinstance(boundary, dict) and "enabled" in boundary and not isinstance(boundary["enabled"], bool):
            errors.append(f"profile {name} boundary enabled must be a boolean")
        evidence = profile.get("evidence") or {}
        if isinstance(evidence, dict):
            for key in ("citation_enabled", "replay_enabled"):
                if key in evidence and not isinstance(evidence[key], bool):
                    errors.append(f"profile {name} evidence {key} must be a boolean")
            if "citation_max_age_sec" in evidence and (
                isinstance(evidence["citation_max_age_sec"], bool)
                or not isinstance(evidence["citation_max_age_sec"], (int, float))
                or evidence["citation_max_age_sec"] <= 0
            ):
                errors.append(f"profile {name} evidence citation_max_age_sec must be a positive number")
        for key, value in (profile.get("findings") or {}).items():
            if key == "redact_secrets":
                if not isinstance(value, bool):
                    errors.append(f"profile {name} findings {key} must be a boolean")
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                errors.append(f"profile {name} findings {key} must be a non-negative number")
        loop_intel = profile.get("loop_intel") or {}
        if isinstance(loop_intel, dict):
            for section, values in loop_intel.items():
                if not isinstance(values, dict):
                    errors.append(f"profile {name} loop_intel {section} must be a mapping")
                    continue
                if "enabled" in values and not isinstance(values["enabled"], bool):
                    errors.append(f"profile {name} loop_intel {section} enabled must be a boolean")
                for key in ("top_k", "poll_repeat", "fail_repeat", "top_n", "max_chars"):
                    if key in values and (
                        isinstance(values[key], bool) or not isinstance(values[key], (int, float)) or values[key] < 0
                    ):
                        errors.append(f"profile {name} loop_intel {section} {key} must be a non-negative number")
        progress = profile.get("progress") or {}
        if progress and not isinstance(progress, dict):
            errors.append(f"profile {name} progress must be a mapping")
        for key in ("max_strikes",):
            if key in progress:
                if isinstance(progress[key], bool) or not isinstance(progress[key], (int, float)) or progress[key] <= 0:
                    errors.append(f"profile {name} progress {key} must be a positive number")
        if "handoff_on_strikes" in progress and not isinstance(progress["handoff_on_strikes"], bool):
            errors.append(f"profile {name} progress handoff_on_strikes must be a boolean")
        mode = str(profile.get("mode", "") or "")
        if mode and mode not in ENGAGEMENT_MODES:
            errors.append(f"profile {name} mode must be one of {'/'.join(ENGAGEMENT_MODES)} (got {mode!r})")
        for key, value in (profile.get("limits") or {}).items():
            if key in _BOOLEAN_LIMIT_KEYS:
                if not isinstance(value, bool):
                    errors.append(f"profile {name} limit {key} must be a boolean")
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(f"profile {name} limit {key} must be numeric")
            elif value < 0:
                errors.append(f"profile {name} limit {key} must be non-negative")
        reference = profile.get("reference_corpus") or {}
        for key in ("enabled", "lessons_in_prompt", "pseudonymize"):
            if key in reference and not isinstance(reference[key], bool):
                errors.append(f"profile {name} reference_corpus {key} must be a boolean")
        local_llm = profile.get("local_llm") or {}
        if "local_only" in local_llm and not isinstance(local_llm["local_only"], bool):
            errors.append(f"profile {name} local_llm local_only must be a boolean")
        for key, value in (profile.get("sinks") or {}).items():
            if not isinstance(value, bool):
                errors.append(f"profile {name} sink {key} must be a boolean")
        pacing = profile.get("pacing") or {}
        if isinstance(pacing, dict) and pacing:
            if "enabled" in pacing and not isinstance(pacing["enabled"], bool):
                errors.append(f"profile {name} pacing enabled must be a boolean")
            for key in _PACING_NONNEGATIVE_KEYS:
                value = pacing.get(key)
                if value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    errors.append(f"profile {name} pacing {key} must be a non-negative number")
            for key in _PACING_SIGNED_KEYS:
                value = pacing.get(key)
                if value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    errors.append(f"profile {name} pacing {key} must be a number")
            windows = pacing.get("sleeper_windows")
            if windows is not None:
                if not isinstance(windows, list) or any(
                    not isinstance(window, str) or not SLEEPER_WINDOW_RE.match(window.strip() or "")
                    for window in windows
                ):
                    errors.append(f"profile {name} pacing sleeper_windows must be a list of HH:MM-HH:MM strings")
            ranges = pacing.get("edr_pause_ranges")
            if ranges is not None:
                if not isinstance(ranges, dict):
                    errors.append(f"profile {name} pacing edr_pause_ranges must be a mapping")
                else:
                    for level, bounds in ranges.items():
                        ok = (
                            not isinstance(level, bool)
                            and isinstance(bounds, (list, tuple))
                            and len(bounds) == 2
                            and all(
                                not isinstance(bound, bool) and isinstance(bound, (int, float)) and bound >= 0
                                for bound in bounds
                            )
                            and float(bounds[0]) <= float(bounds[1])
                        )
                        if not ok:
                            errors.append(
                                f"profile {name} pacing edr_pause_ranges level {level!r} "
                                "must be [low, high] non-negative numbers"
                            )
        for stage_name in profile.get("stages") or {}:
            if stage_name not in known_stages:
                errors.append(f"profile {name} references unknown stage {stage_name!r}")
    try:
        from modules.trigger_policy import validate_triggers

        errors.extend(f"triggers: {error}" for error in validate_triggers(data.get("triggers")))
    except Exception:
        pass
    return errors


__all__ = [
    "DEFAULT_STAGES",
    "ENGAGEMENT_MODES",
    "FALLBACK_AFFINITY",
    "FALLBACK_BOUNDARY",
    "FALLBACK_BUDGET",
    "FALLBACK_EVIDENCE",
    "FALLBACK_ENVIRONMENT",
    "FALLBACK_FINDINGS",
    "FALLBACK_LEASES",
    "FALLBACK_LIMITS",
    "FALLBACK_MODE",
    "FALLBACK_PACING",
    "FALLBACK_CHAINS",
    "FALLBACK_LOCAL_LLM",
    "FALLBACK_OVERLAYS",
    "FALLBACK_PLANNER",
    "FALLBACK_PROGRESS",
    "FALLBACK_REFERENCE_CORPUS",
    "FALLBACK_SINKS",
    "FALLBACK_SS_CVE",
    "FALLBACK_STAGES",
    "FALLBACK_TERMINATION",
    "FALLBACK_WORKER_COMMS",
    "DECOY_MODES",
    "ORCHESTRATOR_YAML_PATH",
    "STAGE_DEFS",
    "TERMINATION_MODES",
    "active_profile",
    "ad_lab_install_path",
    "applied_environment",
    "boundary_config",
    "budget",
    "chain_defaults",
    "chains_config",
    "effective_verbs",
    "evidence_config",
    "engagement_mode",
    "environment",
    "findings_config",
    "leases_config",
    "limits",
    "handoff_config",
    "credential_probe_config",
    "external_agents_config",
    "local_llm_config",
    "set_local_llm",
    "loop_intel_config",
    "overlay_config",
    "pacing",
    "planner_config",
    "profiles",
    "profile_config",
    "progress_config",
    "reference_corpus_config",
    "reload",
    "remove_verb",
    "reset",
    "set_engagement_mode",
    "set_pacing",
    "set_profile",
    "set_stage",
    "sinks",
    "stage_enabled",
    "stage_params",
    "stages",
    "ss_cve_config",
    "termination",
    "upsert_verb",
    "validate_config",
    "verb_config",
    "verb_enabled",
    "worker_comms_config",
    "decoy_config",
    "emulation_config",
    "prompt_packs_config",
    "masquerade_config",
    "behavior_check_config",
    "deception_config",
    "honeytokens_config",
    "FALLBACK_MASQUERADE",
    "FALLBACK_BEHAVIOR_CHECK",
    "FALLBACK_DECEPTION",
    "FALLBACK_HONEYTOKENS",
    "FALLBACK_EMULATION",
    "FALLBACK_PROMPT_PACKS",
]
