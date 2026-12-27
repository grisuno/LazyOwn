"""Operator administration for loop agents, prompts, wrap-ups and visibility.

Built-in lanes come from ``prompt_store``/``harness_prompts`` and keep their
code-owned defaults; this module adds editable metadata, custom agents,
versioned prompt history, wrap-up overrides, agent→MCP/skill visibility and
the trigger editing surface over ``TriggerStore``.
"""

from __future__ import annotations

import re
import time

from modules.loop.paths import load_json, save_json, store_path

KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
STORE_NAME = "agent_admin.json"
BUILTIN_DESCRIPTIONS = {
    "goals": ("Goal decomposer", "Splits the operator goal into verifiable goals and operating constraints."),
    "planner": ("Planner", "Wakes on graph changes, reads the situation and dispatches exploration intents."),
    "worker": ("Worker", "Executes one intent, persists facts/findings and stops."),
    "mainagent": ("Main agent", "Operator chat interface that summarizes context and recommends next actions."),
    "reporter": ("Reporter", "Verifies finding evidence and writes the final finding report."),
    "retester": ("Retester", "Replays finding evidence and chooses the retest verdict."),
}


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _load() -> dict:
    """Load the admin ledger with every section present."""
    raw = load_json(store_path(STORE_NAME), {})
    if not isinstance(raw, dict):
        raw = {}
    raw.setdefault("agents", {})
    raw.setdefault("config", {})
    raw.setdefault("visibility", {})
    raw.setdefault("prompts", {})
    return raw


def _save(raw: dict) -> None:
    """Persist the admin ledger."""
    save_json(store_path(STORE_NAME), raw)


def _prompt_store():
    """Return the prompt override store."""
    from modules.loop import prompt_store

    return prompt_store


def _harness():
    """Return the harness prompt catalog."""
    from modules.loop import harness_prompts

    return harness_prompts


def _builtin_keys() -> tuple[str, ...]:
    """Return the built-in agent lane keys."""
    return tuple(_prompt_store().AGENT_KEYS)


def _is_builtin(key: str) -> bool:
    """Return whether a key names a built-in lane."""
    return str(key or "") in _builtin_keys()


def _custom_agent(raw: dict, key: str) -> dict | None:
    """Return one custom agent record or None."""
    item = (raw.get("agents") or {}).get(key)
    return dict(item) if isinstance(item, dict) else None


def _agent_row(raw: dict, key: str, *, builtin: bool) -> dict:
    """Serialize one agent with metadata, prompt and trigger counts."""
    custom = _custom_agent(raw, key) or {}
    config = dict((raw.get("config") or {}).get(key, {}) or {})
    visibility = dict((raw.get("visibility") or {}).get(key, {}) or {})
    default_name, default_desc = BUILTIN_DESCRIPTIONS.get(key, (key, ""))
    return {
        "key": key,
        "name": str(config.get("name", custom.get("name", default_name)) or default_name),
        "description": str(config.get("description", custom.get("description", default_desc)) or ""),
        "role": str(config.get("role", custom.get("role", "assistant")) or "assistant"),
        "builtin": bool(builtin),
        "enabled": bool(config.get("enabled", custom.get("enabled", True))),
        "created": float(custom.get("created", 0.0) or 0.0),
        "updated": float(custom.get("updated", 0.0) or 0.0),
        "visibility": {"mcp": list(visibility.get("mcp", []) or []), "skill": list(visibility.get("skill", []) or [])},
        "trigger_count": len(list_triggers(key)),
    }


def list_agents() -> list[dict]:
    """Return built-in lanes plus custom agents."""
    raw = _load()
    rows = [_agent_row(raw, key, builtin=True) for key in _builtin_keys()]
    for key in sorted((raw.get("agents") or {}).keys()):
        if key not in _builtin_keys():
            rows.append(_agent_row(raw, key, builtin=False))
    return rows


def get_agent(key: str) -> dict:
    """Return one agent or raise KeyError."""
    key = str(key or "").strip()
    raw = _load()
    if _is_builtin(key) or _custom_agent(raw, key) is not None:
        return _agent_row(raw, key, builtin=_is_builtin(key))
    raise KeyError(f"agent not found: {key}")


def create_agent(body: dict) -> dict:
    """Create a custom agent."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    key = str(body.get("key", "") or "").strip().lower()
    if not key or not KEY_RE.match(key):
        raise ValueError("key must start lowercase and use lowercase letters, digits, '_' or '-' (max 64)")
    if _is_builtin(key):
        raise ValueError("cannot create a built-in agent key")
    raw = _load()
    if _custom_agent(raw, key) is not None:
        raise ValueError("agent key already exists")
    name = str(body.get("name", "") or "").strip()[:120] or key
    raw["agents"][key] = {
        "key": key,
        "name": name,
        "description": str(body.get("description", "") or "")[:4000],
        "role": str(body.get("role", "assistant") or "assistant")[:40],
        "enabled": bool(body.get("enabled", True)),
        "created": _now(),
        "updated": _now(),
    }
    _save(raw)
    return _agent_row(raw, key, builtin=False)


def update_agent(key: str, body: dict) -> dict:
    """Update one agent's metadata/config fields."""
    key = str(key or "").strip()
    raw = _load()
    if not (_is_builtin(key) or _custom_agent(raw, key) is not None):
        raise KeyError(f"agent not found: {key}")
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    config = dict((raw.get("config") or {}).get(key, {}) or {})
    for field in ("name", "description", "role", "model", "profile_id"):
        if field in body:
            config[field] = str(body.get(field) or "")[: (4000 if field == "description" else 200)]
    if "enabled" in body:
        config["enabled"] = bool(body.get("enabled"))
    if "temperature" in body:
        try:
            config["temperature"] = max(0.0, min(2.0, float(body.get("temperature"))))
        except (TypeError, ValueError) as exc:
            raise ValueError("temperature must be a number") from exc
    if "max_turns" in body:
        config["max_turns"] = max(1, int(body.get("max_turns") or 1))
    raw.setdefault("config", {})[key] = config
    if _custom_agent(raw, key) is not None:
        custom = raw["agents"][key]
        for field in ("name", "description", "role"):
            if field in config:
                custom[field] = config[field]
        if "enabled" in config:
            custom["enabled"] = config["enabled"]
        custom["updated"] = _now()
    _save(raw)
    return _agent_row(raw, key, builtin=_is_builtin(key))


def delete_agent(key: str) -> bool:
    """Delete a custom agent; built-ins cannot be deleted."""
    key = str(key or "").strip()
    raw = _load()
    if key not in (raw.get("agents") or {}):
        if _is_builtin(key):
            raise ValueError("built-in agents cannot be deleted")
        return False
    raw["agents"].pop(key, None)
    (raw.get("config") or {}).pop(key, None)
    (raw.get("visibility") or {}).pop(key, None)
    (raw.get("prompts") or {}).pop(key, None)
    _save(raw)
    return True


def get_config(key: str) -> dict:
    """Return merged config for one agent."""
    row = get_agent(key)
    raw = _load()
    config = dict((raw.get("config") or {}).get(key, {}) or {})
    config.setdefault("name", row["name"])
    config.setdefault("description", row["description"])
    config.setdefault("role", row["role"])
    config.setdefault("enabled", row["enabled"])
    return config


def save_config(key: str, body: dict) -> dict:
    """Save config fields for one agent."""
    return update_agent(key, body) | {"config": get_config(key)}


def _custom_prompt(raw: dict, key: str) -> str:
    """Return a custom agent's stored prompt text."""
    versions = (raw.get("prompts") or {}).get(key) or []
    if isinstance(versions, list) and versions:
        return str((versions[-1] or {}).get("text", "") or "")
    return ""


def prompt_payload(key: str) -> dict:
    """Return default, override and effective prompt for one agent."""
    if not _is_builtin(key):
        raw = _load()
        if _custom_agent(raw, key) is None:
            raise KeyError(f"agent not found: {key}")
        override = _custom_prompt(raw, key)
        return {"agent": key, "default": "", "override": override, "effective": override}
    harness = _harness()
    store = _prompt_store()
    return {
        "agent": key,
        "default": harness.render_default(key),
        "override": store.override(key),
        "effective": harness.effective(key),
    }


def save_prompt(key: str, text: str) -> dict:
    """Save a prompt override/body for one agent."""
    if not _is_builtin(key):
        raw = _load()
        if _custom_agent(raw, key) is None:
            raise KeyError(f"agent not found: {key}")
        clean = str(text or "")
        if not clean.strip():
            return reset_prompt(key)
        versions = list((raw.get("prompts") or {}).get(key) or [])
        versions.append({"version": len(versions) + 1, "text": clean, "ts": _now()})
        raw.setdefault("prompts", {})[key] = versions[-50:]
        _save(raw)
        return {"agent": key, "stored": True, "version": len(versions), **prompt_payload(key)}
    result = _prompt_store().set_override(key, str(text or ""))
    return {"agent": key, **result, **prompt_payload(key)}


def reset_prompt(key: str) -> dict:
    """Clear a prompt override for one agent."""
    if not _is_builtin(key):
        raw = _load()
        if _custom_agent(raw, key) is None:
            raise KeyError(f"agent not found: {key}")
        raw.setdefault("prompts", {}).pop(key, None)
        _save(raw)
        return {"agent": key, "stored": False, **prompt_payload(key)}
    cleared = _prompt_store().clear_override(key)
    return {"agent": key, "cleared": bool(cleared), "stored": False, **prompt_payload(key)}


def prompt_versions(key: str) -> list[dict]:
    """Return prompt versions for one agent (built-ins include default)."""
    get_agent(key)
    payload = prompt_payload(key)
    versions = [{"version": 1, "text": payload["default"], "note": "built-in default" if _is_builtin(key) else "empty default"}]
    if _is_builtin(key):
        if payload["override"]:
            versions.append({"version": len(versions) + 1, "text": payload["override"], "note": "operator override", "ts": _now()})
    else:
        raw = _load()
        versions = list((raw.get("prompts") or {}).get(key) or [])
    return versions


def prompt_variables(key: str) -> list[str]:
    """Return template variables used by the prompt for one agent."""
    get_agent(key)
    suffix = "" if _is_builtin(key) else ""
    body = prompt_payload(key)["default"] + suffix
    if _is_builtin(key):
        return sorted(_harness().template_variables(body))
    return sorted(set(re.findall(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}", body)))


def preview_prompt(key: str, values: dict | None = None) -> dict:
    """Render one agent's effective prompt with supplied values."""
    get_agent(key)
    payload = prompt_payload(key)
    values = {str(k): str(v) for k, v in (values or {}).items()}
    if _is_builtin(key):
        rendered = _harness().resolve(key, payload["override"], values)
    else:
        rendered = payload["effective"]
        for name, value in values.items():
            rendered = rendered.replace("{{" + name + "}}", value)
    return {"agent": key, "prompt": rendered, "variables": prompt_variables(key)}


def get_wrapup(key: str, family: str = "per_run") -> dict:
    """Return default, override and effective wrap-up prompt."""
    get_agent(key)
    family = str(family or "per_run")
    if family not in ("per_run", "task_timeout"):
        raise ValueError("family must be per_run or task_timeout")
    if key in _prompt_store().AGENT_KEYS:
        default = _harness().wrapup_prompt(key, family)
        override = _prompt_store().wrapup_override(key, family)
        effective = _harness().effective_wrapup(key, family)
    else:
        default = ""
        override = ""
        effective = ""
    return {"agent": key, "family": family, "default": default, "override": override, "effective": effective}


def save_wrapup(key: str, text: str, family: str = "per_run") -> dict:
    """Save a wrap-up override for one built-in agent lane."""
    get_agent(key)
    if key not in _prompt_store().AGENT_KEYS:
        raise ValueError("wrap-ups are only supported for built-in loop lanes")
    family = str(family or "per_run")
    if family not in ("per_run", "task_timeout"):
        raise ValueError("family must be per_run or task_timeout")
    result = _prompt_store().set_wrapup(key, family, str(text or ""))
    return {"agent": key, "family": family, **result, **get_wrapup(key, family)}


def reset_wrapup(key: str, family: str = "per_run") -> dict:
    """Clear a wrap-up override."""
    get_agent(key)
    if key not in _prompt_store().AGENT_KEYS:
        return {"agent": key, "family": family, "cleared": False}
    family = str(family or "per_run")
    if family not in ("per_run", "task_timeout"):
        raise ValueError("family must be per_run or task_timeout")
    cleared = _prompt_store().clear_wrapup(key, family)
    return {"agent": key, "family": family, "cleared": bool(cleared), **get_wrapup(key, family)}


def get_visibility(key: str) -> dict:
    """Return agent→MCP server ids and skill names visibility."""
    get_agent(key)
    raw = _load()
    entry = (raw.get("visibility") or {}).get(key) or {}
    return {"mcp": list(entry.get("mcp", []) or []), "skill": list(entry.get("skill", []) or [])}


def set_visibility(key: str, body: dict) -> dict:
    """Replace agent→MCP/skill visibility lists."""
    get_agent(key)
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    mcp = body.get("mcp")
    skill = body.get("skill")
    entry = get_visibility(key)
    if mcp is not None:
        if not isinstance(mcp, list):
            raise ValueError("mcp must be a list")
        clean_mcp = []
        for item in mcp[:500]:
            try:
                clean_mcp.append(int(item))
            except (TypeError, ValueError):
                continue
        entry["mcp"] = clean_mcp
    if skill is not None:
        if not isinstance(skill, list):
            raise ValueError("skill must be a list")
        entry["skill"] = [str(item).strip()[:128] for item in skill[:500] if str(item).strip()]
    raw = _load()
    raw.setdefault("visibility", {})[key] = entry
    _save(raw)
    return {"ok": True, **entry}


def list_triggers(agent: str = "") -> list[dict]:
    """Return global triggers, optionally filtered by agent."""
    try:
        from modules.loop_triggers import TriggerStore

        rows = TriggerStore("").list()
    except Exception:
        rows = []
    if agent:
        rows = [row for row in rows if str(row.get("agent", "") or "") == str(agent)]
    return rows


def create_trigger(agent: str, body: dict) -> dict:
    """Create one trigger attributed to an agent."""
    get_agent(agent)
    from modules.loop_triggers import TriggerStore

    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    task_id = str(body.get("task", body.get("task_id", "")) or "")
    store = TriggerStore(task_id)
    item = store.add(
        str(body.get("kind", "interval") or "interval"),
        arg=str(body.get("arg", body.get("value", "")) or ""),
        every_sec=float(body.get("every_sec", body.get("value", 0)) or 0),
        agent=str(body.get("agent", agent) or agent),
        message=str(body.get("message", body.get("prompt", "")) or ""),
    )
    return item


def update_trigger(trigger_id: int, body: dict) -> dict:
    """Update one trigger's enabled flag/agent/arg/prompt."""
    from modules.loop_triggers import TriggerStore

    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    store = TriggerStore(str(body.get("task", body.get("task_id", "")) or ""))
    rows = store.list()
    current = next((row for row in rows if int(row.get("id", 0) or 0) == int(trigger_id)), None)
    if current is None:
        raise KeyError(f"trigger not found: {trigger_id}")
    if "enabled" in body:
        if not store.set_enabled(int(trigger_id), bool(body.get("enabled"))):
            raise KeyError(f"trigger not found: {trigger_id}")
    fields = {k: body.get(k) for k in ("kind", "arg", "agent", "message", "every_sec", "task") if k in body}
    if any(k in fields for k in ("kind", "arg", "message", "every_sec")):
        store.remove(int(trigger_id))
        item = store.add(
            str(fields.get("kind", current.get("kind", "interval")) or "interval"),
            arg=str(fields.get("arg", current.get("arg", "")) or ""),
            every_sec=float(fields.get("every_sec", current.get("every_sec", 0)) or 0),
            agent=str(fields.get("agent", current.get("agent", "")) or ""),
            message=str(fields.get("message", current.get("message", "")) or ""),
        )
        return item
    return next((row for row in store.list() if int(row.get("id", 0) or 0) == int(trigger_id)), current)


def delete_trigger(trigger_id: int, task_id: str = "") -> bool:
    """Delete one trigger."""
    from modules.loop_triggers import TriggerStore

    return bool(TriggerStore(str(task_id or "")).remove(int(trigger_id)))


def skill_visibility(name: str) -> dict:
    """Return which agents can see one skill."""
    raw = _load()
    agents = [key for key, entry in (raw.get("visibility") or {}).items() if name in (entry.get("skill") or [])]
    return {"skill": name, "agents": agents}


def toggle_skill_visibility(name: str, agent: str, visible: bool) -> dict:
    """Grant or revoke one agent's visibility of a skill."""
    get_agent(agent)
    entry = get_visibility(agent)
    skills = list(entry.get("skill", []))
    if visible and name not in skills:
        skills.append(name)
    if not visible and name in skills:
        skills = [s for s in skills if s != name]
    raw = _load()
    raw.setdefault("visibility", {})[agent] = {"mcp": entry.get("mcp", []), "skill": skills}
    _save(raw)
    return {"ok": True, "skill": name, "agent": agent, "visible": bool(visible)}


def resource_visibility(kind: str, resource_id: str) -> dict:
    """Return agents allowed to see one MCP/skill resource."""
    raw = _load()
    agents = []
    for key, entry in (raw.get("visibility") or {}).items():
        if str(kind).lower() == "mcp" and any(str(i) == str(resource_id) for i in entry.get("mcp", []) or []):
            agents.append(key)
        if str(kind).lower() == "skill" and str(resource_id) in (entry.get("skill") or []):
            agents.append(key)
    return {"kind": kind, "id": resource_id, "agents": agents}


def toggle_resource_visibility(kind: str, resource_id: str, agent: str, visible: bool) -> dict:
    """Toggle agent visibility for one MCP/skill resource."""
    if str(kind).lower() == "skill":
        return toggle_skill_visibility(str(resource_id), agent, visible)
    get_agent(agent)
    entry = get_visibility(agent)
    try:
        rid = int(resource_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("mcp resource id must be an integer") from exc
    mcp = list(entry.get("mcp", []))
    if visible and rid not in mcp:
        mcp.append(rid)
    if not visible:
        mcp = [i for i in mcp if i != rid]
    raw = _load()
    raw.setdefault("visibility", {})[agent] = {"mcp": mcp, "skill": entry.get("skill", [])}
    _save(raw)
    return {"ok": True, "kind": kind, "id": rid, "agent": agent, "visible": bool(visible)}


__all__ = [
    "create_agent",
    "create_trigger",
    "delete_agent",
    "delete_trigger",
    "get_agent",
    "get_config",
    "get_visibility",
    "get_wrapup",
    "list_agents",
    "list_triggers",
    "preview_prompt",
    "prompt_payload",
    "prompt_variables",
    "prompt_versions",
    "reset_prompt",
    "reset_wrapup",
    "resource_visibility",
    "save_config",
    "save_prompt",
    "save_wrapup",
    "set_visibility",
    "skill_visibility",
    "toggle_resource_visibility",
    "toggle_skill_visibility",
    "update_agent",
    "update_trigger",
]
