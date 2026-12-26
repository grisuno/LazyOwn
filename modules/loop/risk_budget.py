"""Campaign OPSEC risk budget conditioned by phase and sensor profile.

Risk is accumulated per campaign from real detection-oracle probabilities,
weighted by the current kill-chain phase and by the target's observed sensor
profile rather than a fixed ``execution`` category. State persists in
``sessions/lazy/risk_budget.json``. The default posture is passive tracking
in ``observe`` mode; enforcement (pacing demotion and optional ``go_quiet``
via the shared EdrPacer and NoiseGovernor) is opt-in.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from modules.loop import paths

RISK_FILE = "risk_budget.json"
DEFAULT_LIMIT = 8.0
DEFAULT_COOLDOWN_SEC = 120.0
DEFAULT_DECAY_PER_MIN = 0.25
MAX_FACTOR = 2.0
PHASE_WEIGHTS = {
    "recon": 0.4,
    "enum": 0.6,
    "brute_force": 1.3,
    "exploit": 1.0,
    "credential": 1.2,
    "lateral": 1.1,
    "privesc": 1.1,
    "payload": 1.0,
    "c2": 1.0,
    "intrusion": 1.0,
    "exfiltration": 1.3,
    "impact": 1.5,
    "other": 0.8,
}
ORACLE_CATEGORIES = {
    "recon": "recon",
    "enum": "enum",
    "brute_force": "brute_force",
    "exploit": "exploit",
    "payload": "payload",
    "credential": "credential",
    "lateral": "lateral",
    "privesc": "privesc",
    "c2": "intrusion",
    "command-and-control": "intrusion",
    "exfiltration": "intrusion",
    "impact": "intrusion",
    "intrusion": "intrusion",
    "other": "other",
}
_PHASE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("impact", ("wipe", "ransom", "destroy", "shutdown", "impact")),
    ("exfiltration", ("exfil", "upload", "archive", "steal", "dump config")),
    ("privesc", ("privilege", "privesc", "sudo", "setuid", "escalate", "root", "system")),
    ("credential", ("credential", "password", "hash", "kerberoast", "lsass", "secretsdump", "cred", "dcsync", "ntds")),
    ("lateral", ("lateral", "pivot", "pass-the-hash", "pth", "remote exec", "winrm", "ssh into")),
    ("c2", ("beacon", "callback", "c2", "implant", "stager")),
    ("brute_force", ("brute", "spray", "hydra", "medusa", "guess")),
    ("exploit", ("exploit", "cve-", "rce", "shell", "payload", "inject")),
    ("enum", ("enumerate", "enum", "ldap", "smb", "smbclient", "kerb", "users", "shares")),
    ("recon", ("recon", "scan", "nmap", "probe", "discover", "fingerprint")),
)
_EDR_SENSORS = ("defender", "crowdstrike", "falcon", "sentinelone", "carbon", "cortex", "elastic")
_SENSOR_FACTORS = {"no_edr": 0.7, "sensor_only": 0.8, "behavior-contradicted": 0.9}
DEFAULT_PHASE_COOLDOWNS = {
    "recon": 0.0,
    "enum": 1.0,
    "exploit": 5.0,
    "credential": 8.0,
    "lateral": 10.0,
    "privesc": 8.0,
    "exfiltration": 15.0,
    "impact": 30.0,
    "other": 2.0,
}
DEFAULT_PHASE_DWELL = {
    "recon": 0.0,
    "enum": 1.0,
    "exploit": 3.0,
    "credential": 4.0,
    "lateral": 5.0,
    "privesc": 4.0,
    "exfiltration": 8.0,
    "impact": 10.0,
    "other": 1.0,
}


def _phase_map(config: Mapping[str, Any], key: str, default: Mapping[str, float]) -> dict[str, float]:
    """Return a bounded phase -> seconds map merged over the defaults."""
    out = {str(name): float(value) for name, value in default.items()}
    raw = config.get(key) if isinstance(config, Mapping) else None
    if isinstance(raw, Mapping):
        for name, value in raw.items():
            try:
                out[str(name)] = max(0.0, float(value))
            except (TypeError, ValueError):
                continue
    return out


def _config() -> dict[str, Any]:
    """Return merged risk-budget settings with passive tracking defaults."""
    defaults = {
        "enabled": True,
        "mode": "observe",
        "limit": DEFAULT_LIMIT,
        "go_quiet": False,
        "cooldown_sec": DEFAULT_COOLDOWN_SEC,
        "decay_per_min": DEFAULT_DECAY_PER_MIN,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("risk_budget") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    mode = str(defaults.get("mode", "observe") or "observe").lower()
    defaults["mode"] = mode if mode in ("observe", "enforce", "off") else "observe"
    defaults["go_quiet"] = bool(defaults.get("go_quiet", False))
    for key, fallback in (("limit", DEFAULT_LIMIT), ("cooldown_sec", DEFAULT_COOLDOWN_SEC), ("decay_per_min", DEFAULT_DECAY_PER_MIN)):
        try:
            defaults[key] = max(0.0, float(defaults.get(key, fallback) or fallback))
        except (TypeError, ValueError):
            defaults[key] = fallback
    return defaults


def state_path() -> Path:
    """Return the persisted risk-budget state path."""
    return paths.store_path(RISK_FILE)


def phase_for(text: str, fallback: str = "") -> str:
    """Infer a risk phase from intent or command text.

    Args:
        text: Intent summary or command line.
        fallback: Phase used when nothing matches.

    Returns:
        Canonical phase key such as ``credential`` or ``lateral``.
    """
    haystack = str(text or "").lower()
    for phase, needles in _PHASE_KEYWORDS:
        if any(needle in haystack for needle in needles):
            return phase
    value = str(fallback or "other").strip().lower()
    return value if value in PHASE_WEIGHTS else "other"


def oracle_category(phase: str) -> str:
    """Map a risk phase to a DetectionOracle action category."""
    key = str(phase or "other").strip().lower()
    return ORACLE_CATEGORIES.get(key, key if key in PHASE_WEIGHTS else "other")


def sensor_factor(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """Derive a bounded risk multiplier from a real sensor profile.

    Args:
        profile: Mapping from :func:`modules.loop.sensor_profile.build_sensor_profile`.

    Returns:
        Mapping with ``sensor``, ``factor`` and ``edr_present``.
    """
    dims = profile.get("dimensions") if isinstance(profile, Mapping) else None
    sensor = str((dims or {}).get("sensor", "") if isinstance(dims, Mapping) else "").lower()
    if not sensor and isinstance(profile, Mapping):
        sensor = str(profile.get("edr_profile", "") or "").lower()
    edr = bool(sensor) and any(token in sensor for token in _EDR_SENSORS)
    factor = 1.0
    if edr:
        factor = 1.35
    elif sensor in _SENSOR_FACTORS:
        factor = _SENSOR_FACTORS[sensor]
    elif sensor and sensor != "unknown":
        factor = 1.1
    if isinstance(profile, Mapping) and profile.get("contradicted_services"):
        factor *= 0.85
    return {"sensor": sensor or "unknown", "factor": round(min(MAX_FACTOR, max(0.25, factor)), 4), "edr_present": edr}


def _default_state() -> dict[str, Any]:
    """Return an empty risk-budget state mapping."""
    return {"tasks": {}}


def load_state() -> dict[str, Any]:
    """Load the risk-budget state, returning an empty mapping on error."""
    try:
        target = state_path()
        if not target.is_file():
            return _default_state()
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("tasks"), dict) else _default_state()
    except Exception:
        return _default_state()


def save_state(state: Mapping[str, Any]) -> bool:
    """Persist the risk-budget state atomically.

    Args:
        state: State mapping with a ``tasks`` mapping.

    Returns:
        True when written, False on I/O failure.
    """
    try:
        target = state_path()
        target.write_text(json.dumps(dict(state), indent=2, sort_keys=True), encoding="utf-8")
        paths.restrict_file(target)
        return True
    except Exception:
        return False


def _task_entry(state: dict[str, Any], task_id: str) -> dict[str, Any]:
    """Return (creating when absent) one task's mutable state entry."""
    tasks = state.setdefault("tasks", {})
    key = str(task_id or "campaign")
    entry = tasks.get(key)
    if not isinstance(entry, dict):
        entry = {"accumulated": 0.0, "charges": 0, "phase": "other", "updated_at": time.time()}
        tasks[key] = entry
    return entry


def _decayed(entry: dict[str, Any], now: float, decay_per_min: float) -> float:
    """Return the time-decayed accumulated risk for one entry."""
    accumulated = float(entry.get("accumulated", 0.0) or 0.0)
    last = float(entry.get("updated_at", now) or now)
    minutes = max(0.0, (now - last) / 60.0)
    return max(0.0, accumulated - minutes * max(0.0, decay_per_min))


def charge(
    task_id: str,
    probability: float,
    *,
    phase: str = "",
    text: str = "",
    profile: Mapping[str, Any] | None = None,
    persist: bool = True,
    now: float | None = None,
) -> dict[str, Any]:
    """Accumulate one oracle probability into the campaign risk budget.

    Args:
        task_id: Campaign/task identifier.
        probability: Oracle detection probability in ``[0, 1]``.
        phase: Explicit phase; inferred from *text* when empty.
        text: Intent or command text for phase inference.
        profile: Sensor profile mapping for weighting.
        persist: Write the state store when True.
        now: Injectable epoch seconds for tests.

    Returns:
        Mapping with accumulated risk, effective probability, weights and
        over-limit / go-quiet verdicts.
    """
    config = _config()
    moment = time.time() if now is None else float(now)
    resolved_phase = str(phase or phase_for(text)).strip().lower()
    if resolved_phase not in PHASE_WEIGHTS:
        resolved_phase = "other"
    phase_weight = float(PHASE_WEIGHTS[resolved_phase])
    sensor = sensor_factor(profile)
    effective = min(1.0, max(0.0, float(probability or 0.0))) * phase_weight * float(sensor["factor"])
    state = load_state()
    entry = _task_entry(state, task_id)
    base = _decayed(entry, moment, float(config["decay_per_min"]))
    accumulated = round(base + effective, 4)
    entry.update(
        {
            "accumulated": accumulated,
            "charges": int(entry.get("charges", 0) or 0) + 1,
            "phase": resolved_phase,
            "sensor": sensor["sensor"],
            "sensor_factor": sensor["factor"],
            "updated_at": moment,
        }
    )
    phase_last = entry.get("phase_last")
    if not isinstance(phase_last, dict):
        phase_last = {}
        entry["phase_last"] = phase_last
    phase_last[resolved_phase] = moment
    if persist:
        save_state(state)
    limit = float(config["limit"])
    over = limit > 0 and accumulated >= limit
    quiet = bool(config["go_quiet"]) and config["mode"] == "enforce" and over
    return {
        "task_id": str(task_id or "campaign"),
        "accumulated": accumulated,
        "effective_probability": round(effective, 4),
        "phase": resolved_phase,
        "oracle_category": oracle_category(resolved_phase),
        "phase_weight": phase_weight,
        "sensor": sensor["sensor"],
        "sensor_factor": sensor["factor"],
        "limit": limit,
        "mode": config["mode"],
        "over_limit": over,
        "go_quiet": quiet,
        "cooldown_sec": float(config["cooldown_sec"]),
    }


def current(task_id: str, *, now: float | None = None) -> dict[str, Any]:
    """Return the current decayed risk state for one task."""
    config = _config()
    moment = time.time() if now is None else float(now)
    state = load_state()
    entry = _task_entry(state, task_id)
    accumulated = _decayed(entry, moment, float(config["decay_per_min"]))
    limit = float(config["limit"])
    return {
        "task_id": str(task_id or "campaign"),
        "accumulated": round(accumulated, 4),
        "charges": int(entry.get("charges", 0) or 0),
        "phase": str(entry.get("phase", "other")),
        "sensor": str(entry.get("sensor", "unknown")),
        "limit": limit,
        "mode": config["mode"],
        "over_limit": limit > 0 and accumulated >= limit,
        "go_quiet_requested": bool(config["go_quiet"]),
        "mode_enforce": config["mode"] == "enforce",
    }


def reset(task_id: str) -> bool:
    """Reset one task's accumulated risk."""
    state = load_state()
    tasks = state.setdefault("tasks", {})
    if str(task_id or "campaign") in tasks:
        tasks.pop(str(task_id or "campaign"), None)
    return save_state(state)


def assess_candidate(
    text: str,
    task_id: str = "",
    *,
    profile: Mapping[str, Any] | None = None,
    annotate: Any = None,
) -> dict[str, Any]:
    """Assess one candidate with the real oracle using its inferred phase.

    Args:
        text: Candidate summary/command.
        task_id: Owning task id.
        profile: Optional prebuilt sensor profile.
        annotate: Injectable oracle callable ``(command, category) -> dict``.

    Returns:
        Mapping with probability, phase, category, oracle details and
        sensor weighting; never raises.
    """
    phase = phase_for(text)
    category = oracle_category(phase)
    data_profile = profile
    if data_profile is None:
        try:
            from modules.loop import sensor_profile

            data_profile = sensor_profile.build_sensor_profile(task_id)
        except Exception:
            data_profile = {}
    assessment: dict[str, Any] | None = None
    try:
        if annotate is None:
            from modules.loop_ai_bridge import annotate_detection as annotate
        assessment = annotate(str(text), category)
    except Exception:
        assessment = None
    raw_probability = float((assessment or {}).get("probability", 0.0) or 0.0)
    sensor = sensor_factor(data_profile)
    probability = min(1.0, max(0.0, raw_probability * float(PHASE_WEIGHTS.get(phase, 1.0))))
    return {
        "text": str(text or "")[:200],
        "phase": phase,
        "category": category,
        "raw_probability": round(raw_probability, 4),
        "probability": round(probability, 4),
        "sigma_names": list((assessment or {}).get("sigma_names") or []),
        "recommendation": str((assessment or {}).get("recommendation", "") or "")[:200],
        "sensor": sensor["sensor"],
        "sensor_factor": sensor["factor"],
        "oracle_available": assessment is not None,
    }


def phase_cooldown_sec(phase: str, config: Mapping[str, Any] | None = None) -> float:
    """Return the per-phase cooldown seconds."""
    cfg = config or _config()
    return float(_phase_map(cfg, "phase_cooldowns", DEFAULT_PHASE_COOLDOWNS).get(str(phase or "other"), 0.0))


def phase_dwell_sec(phase: str, config: Mapping[str, Any] | None = None) -> float:
    """Return the per-phase dwell seconds before the next risky action."""
    cfg = config or _config()
    return float(_phase_map(cfg, "phase_dwell", DEFAULT_PHASE_DWELL).get(str(phase or "other"), 0.0))


def blocks_dispatch(task_id: str, *, now: float | None = None, config: Mapping[str, Any] | None = None) -> bool:
    """Return True when the hard campaign detection budget blocks new work.

    Unlike the advisory per-candidate demotion, an enforced risk budget is a
    hard per-campaign cap: once accumulated risk reaches the limit under
    ``mode=enforce``, dispatch pauses until decay/reset brings it below.
    """
    cfg = dict(config or _config())
    if not cfg.get("enabled", True) or cfg.get("mode") != "enforce":
        return False
    moment = time.time() if now is None else float(now)
    state = load_state()
    entry = _task_entry(state, task_id)
    accumulated = _decayed(entry, moment, float(cfg.get("decay_per_min", DEFAULT_DECAY_PER_MIN)))
    limit = float(cfg.get("limit", DEFAULT_LIMIT) or 0.0)
    return limit > 0 and accumulated >= limit


def phase_pacing(
    task_id: str,
    text_or_phase: str = "",
    *,
    now: float | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return dwell/cooldown pacing and go-quiet state for one phase.

    Args:
        task_id: Campaign/task identifier.
        text_or_phase: Phase name or intent/command text to infer it from.
        now: Injectable epoch seconds.
        config: Optional config override.

    Returns:
        ``{phase, action, dwell_sec, cooldown_sec, cooldown_remaining_sec,
        wait_sec, over_limit, go_quiet}``.
    """
    cfg = dict(config or _config())
    moment = time.time() if now is None else float(now)
    raw = str(text_or_phase or "").strip().lower()
    phase = raw if raw in PHASE_WEIGHTS else phase_for(raw)
    state = load_state()
    entry = _task_entry(state, task_id)
    accumulated = _decayed(entry, moment, float(cfg.get("decay_per_min", DEFAULT_DECAY_PER_MIN)))
    limit = float(cfg.get("limit", DEFAULT_LIMIT) or 0.0)
    over = limit > 0 and accumulated >= limit
    quiet = bool(cfg.get("go_quiet", False)) and cfg.get("mode") == "enforce" and over
    cooldown = phase_cooldown_sec(phase, cfg)
    phase_last = entry.get("phase_last") if isinstance(entry.get("phase_last"), Mapping) else {}
    try:
        last = float(phase_last.get(phase, 0.0) or 0.0)
    except (TypeError, ValueError):
        last = 0.0
    remaining = max(0.0, cooldown - max(0.0, moment - last)) if last > 0 else 0.0
    dwell = phase_dwell_sec(phase, cfg)
    if over:
        dwell = dwell * 2.0
    wait = max(remaining, dwell if over else 0.0, 0.0)
    if quiet:
        action = "go_quiet"
    elif cfg.get("mode") == "enforce" and over:
        action = "paused"
    elif remaining > 0.0:
        action = "cooldown"
    else:
        action = "normal"
    return {
        "task_id": str(task_id or "campaign"),
        "phase": phase,
        "action": action,
        "dwell_sec": round(dwell, 3),
        "cooldown_sec": round(cooldown, 3),
        "cooldown_remaining_sec": round(remaining, 3),
        "wait_sec": round(wait, 3),
        "over_limit": over,
        "go_quiet": quiet,
    }


def should_go_quiet(task_id: str) -> bool:
    """Return whether quiet mode is enforced and the budget is exhausted."""
    config = _config()
    if not config.get("enabled", True) or config.get("mode") != "enforce" or not config.get("go_quiet", False):
        return False
    return bool(current(task_id).get("over_limit", False))


def apply_quiet(command: str, task_id: str) -> str:
    """Return a quieter command variant while go-quiet is active.

    Args:
        command: Planned command line.
        task_id: Campaign id driving the budget state.

    Returns:
        The original command unless quiet mode is active; otherwise the
        shared EdrPacer's downgraded variant.
    """
    if not should_go_quiet(task_id):
        return command
    try:
        from modules.loop_guardrails import EdrPacer

        pacer = EdrPacer.from_config(initial_score=10.0)
        return pacer.quieten(str(command or ""))
    except Exception:
        return str(command or "")


def quiet_delay(task_id: str) -> float:
    """Return an inter-step delay recommendation for quiet or cooling state."""
    config = _config()
    if config.get("mode") != "enforce" or not config.get("enabled", True):
        return 0.0
    state = current(task_id)
    if not state.get("over_limit") and not config.get("go_quiet"):
        return 0.0
    if not should_go_quiet(task_id):
        return 0.0
    try:
        from modules.loop_guardrails import EdrPacer

        pacer = EdrPacer.from_config(initial_score=10.0)
        return float(pacer.inter_step_delay())
    except Exception:
        return float(config.get("cooldown_sec", DEFAULT_COOLDOWN_SEC))


def quiet_governor(task_id: str) -> Any:
    """Return a NoiseGovernor with reduced rate during quiet mode, else None."""
    if not should_go_quiet(task_id):
        return None
    try:
        from modules.loop.noise_governor import NoiseGovernor

        base = NoiseGovernor.from_config()
        return NoiseGovernor(
            rps=max(0.1, base.rps * 0.5),
            burst=max(1, base.burst // 2),
            max_in_flight=1,
            cache_ttl_sec=base.cache_ttl_sec,
            enabled=True,
        )
    except Exception:
        return None


def report(task_id: str = "") -> dict[str, Any]:
    """Return a JSON-ready risk-budget report for the CLI or logs."""
    state = load_state()
    tasks = state.get("tasks", {})
    if task_id:
        return {"config": _config(), "task": current(task_id), "entry": tasks.get(str(task_id), {})}
    return {
        "config": _config(),
        "tasks": {key: current(key) for key in sorted(tasks)},
    }


__all__ = [
    "DEFAULT_COOLDOWN_SEC",
    "DEFAULT_LIMIT",
    "DEFAULT_PHASE_COOLDOWNS",
    "DEFAULT_PHASE_DWELL",
    "blocks_dispatch",
    "phase_cooldown_sec",
    "phase_dwell_sec",
    "phase_pacing",
    "ORACLE_CATEGORIES",
    "PHASE_WEIGHTS",
    "RISK_FILE",
    "apply_quiet",
    "assess_candidate",
    "charge",
    "current",
    "load_state",
    "oracle_category",
    "phase_for",
    "quiet_delay",
    "quiet_governor",
    "report",
    "reset",
    "save_state",
    "sensor_factor",
    "should_go_quiet",
    "state_path",
]
