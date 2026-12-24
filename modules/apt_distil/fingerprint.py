"""Deterministic scenario fingerprints for campaign experience learning.

The fingerprint intentionally excludes lab-specific addresses: repeated runs of
the same gym against new container IPs must land on the same key. It combines
the gym/challenge identity, the active EDR profile and the observed service
stack (name and version), with a stable hash suffix for indexing.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from modules.loop.paths import traffic_template

ENV_EDR_PROFILE = "LAZYOWN_EDR_PROFILE"
UNKNOWN_STACK = "unknown-stack"
GENERAL_SCENARIO = "general"
NO_EDR = "noedr"
MAX_SERVICES = 16
MAX_ACTION_CHARS = 240

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SECRET_FLAG_RE = re.compile(
    r"(?i)(pass(?:word)?|pwd|token|secret|api[_-]?key|authorization|bearer)(\s*[=:]\s*)(\S+)"
)


def normalize_action_id(command: str) -> str:
    """Return a target-neutral, secret-masked action identifier.

    Args:
        command: Raw command line, intent text or chain identifier.

    Returns:
        Stable action key bounded to :data:`MAX_ACTION_CHARS`.
    """
    text = str(command or "").strip()
    if not text:
        return ""
    text = _SECRET_FLAG_RE.sub(r"\1\2{redacted}", text)
    try:
        from modules.reference_corpus.normalization import mask_secrets

        text = mask_secrets(text)
    except Exception:
        pass
    try:
        text = traffic_template(text)
    except Exception:
        text = _IPV4_RE.sub("{target}", text)
    return " ".join(text.split())[:MAX_ACTION_CHARS]


def _slug(value: str, fallback: str = "") -> str:
    slug = _SLUG_RE.sub("_", str(value or "").strip().lower()).strip("_")
    return slug[:48] or fallback


def _record_scope_values(record: Mapping[str, Any] | None) -> list[str]:
    values: list[str] = []
    for item in (record or {}).get("scope", []) or []:
        if isinstance(item, Mapping):
            value = str(item.get("value", "") or "").strip()
        else:
            value = str(item or "").strip()
        if value and value not in values:
            values.append(value)
    return values


def _active_gym_for_record(record: Mapping[str, Any] | None) -> dict[str, Any]:
    try:
        from modules.gym_registry import active_run_for_target, get_active_runs, load_definitions

        runs = get_active_runs()
    except Exception:
        return {}
    if not runs:
        return {}
    values = _record_scope_values(record)
    target_value = str((record or {}).get("target", "") or "").strip()
    if target_value:
        values.append(target_value)
    goal = str((record or {}).get("goal", "") or "")
    values.extend(_IPV4_RE.findall(goal))
    matched: list[dict[str, Any]] = []
    seen_runs: set[str] = set()
    for value in values:
        run = active_run_for_target(value)
        run_id = str(run.get("run_id", "") or "")
        if run and run_id not in seen_runs:
            seen_runs.add(run_id)
            matched.append(run)
    if len(matched) == 1:
        run = matched[0]
    elif len(runs) == 1 and not values:
        run = runs[0]
    else:
        return {}
    challenge_id = str(run.get("challenge_id", "") or "")
    scenario = ""
    try:
        definition = load_definitions().get(challenge_id) or {}
        scenario = str(definition.get("scenario", "") or "")
    except Exception:
        scenario = ""
    return {
        "gym_id": challenge_id,
        "scenario": scenario,
        "run_id": str(run.get("run_id", "") or ""),
    }


def _resolve_edr_profile(explicit: str = "", record: Mapping[str, Any] | None = None) -> str:
    if explicit:
        return _slug(explicit, NO_EDR)
    launch = (record or {}).get("launch_context") or {}
    if isinstance(launch, Mapping):
        value = str(launch.get("edr_profile", "") or launch.get("edr", "") or "").strip()
        if value:
            return _slug(value, NO_EDR)
    try:
        from modules import orchestrator_config

        value = str(orchestrator_config.edr_config().get("active", "") or "").strip()
        if value:
            return _slug(value, NO_EDR)
    except Exception:
        pass
    return _slug(os.environ.get(ENV_EDR_PROFILE, "") or "", NO_EDR)


def _normalize_service(name: str, version: str = "") -> str:
    raw = str(name or "").strip()
    if raw and not version and ":" in raw:
        raw, _, version = raw.partition(":")
    label = _slug(raw, "")
    ver = _slug(version, "")
    if not label:
        return ""
    return f"{label}:{ver}" if ver else label


def _services_from_world_model(
    record: Mapping[str, Any] | None, sessions_dir: Path | str | None = None
) -> list[str]:
    try:
        from modules.world_model import read_state_dict

        if sessions_dir is not None:
            base = Path(sessions_dir)
        else:
            try:
                from modules import lazy_loop

                base = Path(lazy_loop.SESSIONS_DIR)
            except Exception:
                base = Path("sessions")
        state = read_state_dict(base / "world_model.json") or {}
    except Exception:
        return []
    hosts = state.get("hosts") if isinstance(state, Mapping) else None
    if not isinstance(hosts, Mapping):
        return []
    scope = {value.lower() for value in _record_scope_values(record)}
    goal = str((record or {}).get("goal", "") or "").lower()
    found: list[str] = []
    for ip, host in hosts.items():
        host_ip = str((host or {}).get("ip", ip) if isinstance(host, Mapping) else ip).lower()
        if scope and host_ip not in scope and host_ip not in goal:
            continue
        services = (host or {}).get("services") if isinstance(host, Mapping) else None
        if isinstance(services, Mapping):
            rows = services.values()
        elif isinstance(services, list):
            rows = services
        else:
            rows = ()
        for service in rows:
            if not isinstance(service, Mapping):
                continue
            name = str(service.get("name", "") or service.get("service", "") or "")
            version = str(service.get("version", "") or service.get("product", "") or "")
            label = _normalize_service(name, version)
            if label and label not in found:
                found.append(label)
    return sorted(found)[:MAX_SERVICES]


def scenario_fingerprint(
    record: Mapping[str, Any] | None,
    *,
    task_id: str = "",
    services: Iterable[str] | None = None,
    gym_id: str = "",
    scenario: str = "",
    edr_profile: str = "",
    sessions_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Build the scenario identity for one task or explicit context.

    Args:
        record: Task record (optional).
        task_id: Task id used in the returned metadata.
        services: Explicit service labels override the world-model scan.
        gym_id: Explicit gym/challenge identity override.
        scenario: Explicit scenario label override.
        edr_profile: Explicit EDR catalogue key override.
        sessions_dir: Sessions root override for the world-model lookup.

    Returns:
        Mapping with ``scenario_key`` and its normalised components.
    """
    record = record or {}
    active = _active_gym_for_record(record)
    resolved_gym = _slug(gym_id or str(active.get("gym_id", "")), GENERAL_SCENARIO)
    resolved_scenario = _slug(scenario or str(active.get("scenario", "")), "")
    if services is None:
        stack = _services_from_world_model(record, sessions_dir)
    else:
        cleaned = {_normalize_service(str(item), "") for item in services if str(item or "").strip()}
        stack = sorted(label for label in cleaned if label)[:MAX_SERVICES]
    resolved_edr = _resolve_edr_profile(edr_profile, record)
    parts = [
        resolved_gym or GENERAL_SCENARIO,
        resolved_scenario or resolved_gym or GENERAL_SCENARIO,
        resolved_edr,
        ",".join(stack) if stack else UNKNOWN_STACK,
    ]
    digest = hashlib.sha256("|".join(parts).encode("utf-8", "replace")).hexdigest()[:12]
    label = _slug(f"{resolved_gym}_{resolved_edr}", GENERAL_SCENARIO)
    return {
        "task_id": str(task_id or ""),
        "scenario_key": f"{label}:{digest}",
        "gym_id": resolved_gym if resolved_gym != GENERAL_SCENARIO else "",
        "scenario": resolved_scenario,
        "edr_profile": resolved_edr,
        "services": stack,
        "fingerprint_parts": parts,
    }


__all__ = [
    "ENV_EDR_PROFILE",
    "GENERAL_SCENARIO",
    "NO_EDR",
    "normalize_action_id",
    "scenario_fingerprint",
]
