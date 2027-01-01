"""Flask configurator service for the autonomous loop.

One shared service backing the ``/loop/configurator`` page and the
``/api/loop/options``, ``/api/loop/skills`` and ``/api/loop/configurator``
routes. It reads the unified launch schema, skill packs, destructive gate,
orchestrator profiles, pacing, selectors, limits, budget and environment,
and applies allowlisted edits (engine mode, profile, harness, confirm
destructive, skill toggles, selector toggles, pacing knobs and the
beacon_loop action ladder patch) through the existing persistence homes.
"""

from __future__ import annotations

from typing import Any

CONFIGURATOR_SCHEMA = "loop-configurator/v1"
PACING_EDITABLE = frozenset(
    {
        "enabled",
        "jitter_pct_min",
        "jitter_pct_max",
        "max_delay_sec",
        "round_sleep_sec",
    }
)
_TRUTHY = frozenset({"true", "1", "yes", "on"})
_FALSY = frozenset({"false", "0", "no", "off"})


def _bool(value: Any) -> bool:
    """Coerce a bool-like request value; raises ValueError when unknown."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value or "").strip().lower()
    if text in _TRUTHY:
        return True
    if text in _FALSY:
        return False
    raise ValueError(f"not a boolean: {value!r}")


def selector_names() -> list[str]:
    """Return the registered selector names in cascade order."""
    try:
        from modules.selection.registry import all_selectors

        return [str(selector.name) for selector in all_selectors()]
    except Exception:
        return []


def snapshot() -> dict[str, Any]:
    """Return every configurator section as one JSON-safe mapping."""
    from modules import orchestrator_config
    from modules.lazy_loop import LOOP_ENGINE_MODES, loop_engine_mode
    from modules.loop import destructive, launch, skills

    data: dict[str, Any] = {
        "schema": CONFIGURATOR_SCHEMA,
        "config": {
            "loop_engine": loop_engine_mode(),
            "modes": list(LOOP_ENGINE_MODES),
            "profile": orchestrator_config.active_profile(),
            "profiles": sorted(orchestrator_config.profiles().keys()),
            "confirm_destructive": orchestrator_config.confirm_destructive(),
            "harness": bool((orchestrator_config._section() or {}).get("harness", False)),
        },
        "launch": launch.options_catalog(),
        "skills": skills.catalogue(),
        "destructive": destructive.catalogue(),
        "selectors": {
            "available": selector_names(),
            "toggles": orchestrator_config.selectors(),
        },
    }
    for key, getter in (
        ("pacing", orchestrator_config.pacing),
        ("limits", orchestrator_config.limits),
        ("budget", orchestrator_config.budget),
        ("environment", orchestrator_config.environment),
        ("termination", orchestrator_config.termination),
        ("progress", orchestrator_config.progress_config),
        ("external_agents", lambda: orchestrator_config.external_agents_config("external_agent")),
    ):
        try:
            data[key] = getter()
        except Exception:
            data[key] = {}
    try:
        from modules.local_llm_profile import public as _local_public

        data["local_llm"] = _local_public()
    except Exception:
        data["local_llm"] = {}
    try:
        from modules.loop import action_spec

        data["actions"] = action_spec.catalogue()
    except Exception:
        data["actions"] = {"schema": "loop-actions/v1", "actions": []}
    try:
        from modules import beacon_loop_actions

        data["beacon_loop"] = beacon_loop_actions.catalogue()
    except Exception:
        data["beacon_loop"] = {"schema": "beacon-loop-actions/v1", "platforms": {}}
    return data


def apply(body: dict[str, Any]) -> dict[str, Any]:
    """Apply an allowlisted configurator patch and return the fresh snapshot.

    Args:
        body: Untrusted JSON mapping with any of ``loop_engine``,
            ``confirm_destructive``, ``profile``, ``harness``, ``skills``
            (mapping of skill id to bool), ``selectors`` (mapping of
            selector name to bool) and ``pacing`` (mapping of pacing key to
            value).

    Returns:
        Parsed snapshot plus an ``applied`` list.

    Raises:
        ValueError: A key or value failed validation.
        KeyError: An unknown skill id, selector, profile or pacing key.
    """
    from modules import orchestrator_config
    from modules.lazy_loop import LOOP_ENGINE_MODES, loop_engine_mode
    from modules.loop import skills

    editable = {
        "loop_engine", "confirm_destructive", "profile", "harness", "skills",
        "selectors", "pacing", "local_llm", "external_agents", "beacon_loop",
    }
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    unknown = sorted(key for key in body if key not in editable)
    if unknown:
        raise ValueError(f"unknown configurator key(s): {', '.join(unknown)}")
    provided = [key for key in body if key in editable]
    loop_engine = ""
    if "loop_engine" in body:
        loop_engine = str(body.get("loop_engine") or "").strip().lower()
        if loop_engine not in LOOP_ENGINE_MODES:
            raise ValueError("loop_engine must be one of " + ", ".join(LOOP_ENGINE_MODES))
    confirm_destructive = _bool(body.get("confirm_destructive")) if "confirm_destructive" in body else None
    harness = _bool(body.get("harness")) if "harness" in body else None
    profile = ""
    if "profile" in body:
        profile = str(body.get("profile") or "").strip()
        if profile not in orchestrator_config.profiles():
            raise KeyError(f"unknown profile: {profile}")
    validated_skills: list[tuple[str, bool]] = []
    if "skills" in body:
        toggles = body.get("skills")
        if not isinstance(toggles, dict):
            raise ValueError("skills must be an object of skill id to boolean")
        for skill_id, enabled in toggles.items():
            key = str(skill_id or "").strip().lower()
            if skills.get_skill(key) is None:
                raise KeyError(f"unknown skill: {key}")
            validated_skills.append((key, _bool(enabled)))
    validated_selectors: list[tuple[str, bool]] = []
    if "selectors" in body:
        toggles = body.get("selectors")
        if not isinstance(toggles, dict):
            raise ValueError("selectors must be an object of selector name to boolean")
        known = set(selector_names())
        for name, enabled in toggles.items():
            key = str(name or "").strip()
            if key not in known:
                raise KeyError(f"unknown selector: {key}")
            validated_selectors.append((key, _bool(enabled)))
    validated_local_llm: dict[str, Any] = {}
    if "local_llm" in body:
        from modules.local_llm_profile import normalize_patch

        validated_local_llm = normalize_patch(body.get("local_llm"))
    validated_pacing: list[tuple[str, Any]] = []
    if "pacing" in body:
        toggles = body.get("pacing")
        if not isinstance(toggles, dict):
            raise ValueError("pacing must be an object")
        for key, raw in toggles.items():
            name = str(key or "").strip()
            if name not in PACING_EDITABLE:
                raise KeyError(f"pacing key not editable: {name}")
            if name == "enabled":
                validated_pacing.append((name, _bool(raw)))
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"pacing {name} must be numeric") from exc
            if number < 0:
                raise ValueError(f"pacing {name} must be non-negative")
            validated_pacing.append((name, number))
    validated_beacon_loop: dict[str, Any] | None = None
    if "beacon_loop" in body:
        from modules import beacon_loop_actions

        validated_beacon_loop = beacon_loop_actions.normalize_patch(body.get("beacon_loop"))
    applied: list[str] = []
    if loop_engine:
        from core.config import load_payload, save_payload

        payload = load_payload()
        payload["loop_engine"] = loop_engine
        save_payload(payload)
    if confirm_destructive is not None:
        orchestrator_config.set_confirm_destructive(confirm_destructive)
    if profile:
        orchestrator_config.set_profile(profile)
    if harness is not None:
        orchestrator_config.set_harness(harness)
    if validated_skills:
        for key, enabled in validated_skills:
            skills.set_enabled(key, enabled)
    if validated_selectors:
        for key, enabled in validated_selectors:
            orchestrator_config.set_selector(key, enabled)
    if validated_pacing:
        for name, value in validated_pacing:
            orchestrator_config.set_pacing(name, value)
    if validated_local_llm:
        orchestrator_config.set_local_llm(validated_local_llm)
    if "external_agents" in body and isinstance(body.get("external_agents"), dict):
        allowed_external = {
            "enabled", "source_ref", "bind_host", "port", "proxy_port", "allow_remote",
            "database_mode", "database_dsn_env", "database_image", "database_name",
            "database_user", "database_port", "database_volume", "setup_token_env",
            "admin_password_env", "llm_provider", "llm_model", "llm_base_url",
            "llm_api_key_env", "health_path", "build_timeout_sec",
            "startup_timeout_sec", "stop_timeout_sec", "extra_args",
        }
        patch = body.get("external_agents")
        unknown_external = sorted(key for key in patch if key not in allowed_external)
        if unknown_external:
            raise ValueError(f"unknown external_agents keys: {', '.join(unknown_external)}")
        clean_patch: dict[str, Any] = {}
        bool_external = {"enabled", "allow_remote"}
        int_external = {"port", "proxy_port", "database_port"}
        text_external = allowed_external - bool_external - int_external - {"extra_args"}
        for key, raw in patch.items():
            if key in bool_external:
                clean_patch[key] = _bool(raw)
            elif key in int_external:
                value = int(raw)
                if not 1 <= value <= 65535:
                    raise ValueError(f"external_agents.{key} must be a TCP port")
                clean_patch[key] = value
            elif key == "extra_args":
                values = raw if isinstance(raw, list) else str(raw or "").split()
                if any("\x00" in str(item) for item in values):
                    raise ValueError("external_agents.extra_args contains a null byte")
                clean_patch[key] = [str(item) for item in values][:40]
            elif key in text_external:
                value = str(raw or "").strip()
                if len(value) > 300 or any(ch in value for ch in ("\x00", "\n", "\r")):
                    raise ValueError(f"external_agents.{key} is invalid")
                clean_patch[key] = value
        bind = str(clean_patch.get("bind_host", ""))
        if bind and bind not in ("127.0.0.1", "localhost") and not clean_patch.get("allow_remote", False):
            raise ValueError("external_agents remote bind requires allow_remote=true")
        patch = clean_patch
        from core.config import load_payload, save_payload

        payload = load_payload() or {}
        orchestrator = payload.setdefault("orchestrator", {})
        profiles = orchestrator.setdefault("external_agents", {})
        profile = dict(profiles.get("external_agent") or {})
        profile.update(patch)
        profiles["external_agent"] = profile
        save_payload(payload)
    if validated_beacon_loop is not None:
        from modules import beacon_loop_actions

        beacon_loop_actions.apply_patch(validated_beacon_loop)
    applied = provided
    data = snapshot()
    data["applied"] = applied
    data["loop_engine_current"] = loop_engine_mode()
    return data


__all__ = [
    "CONFIGURATOR_SCHEMA",
    "PACING_EDITABLE",
    "apply",
    "selector_names",
    "snapshot",
]
