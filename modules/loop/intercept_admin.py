"""Operator administration for intercept rules, asset gates and judge usage.

Owns the global/task-level rule CRUD that sits beside ``Guard`` and
``AssetGate`` without duplicating their enforcement paths, plus the
explainable approval history/execution lookup and the fallback judge's
token-usage view.
"""

from __future__ import annotations

import ipaddress
import time
from datetime import UTC, datetime
from typing import Any

from modules.loop.paths import load_json, save_json, store_path

DEFAULT_ENABLED_TOOLS = (
    "bash",
    "shell",
    "shell_open",
    "shell_send",
    "shell_close",
    "chainstep",
    "web_search",
    "websearch",
    "launch",
    "python",
    "codemode",
)
MAX_TOOL_CONFIG = 128
MAX_RULE_TEXT = 300
VALID_ASSET_KINDS = ("exact_domain", "exact_ip", "exact_url", "fuzzy_domain", "fuzzy_ip", "fuzzy_url", "cidr")
VALID_STATUS = ("pending", "allowed", "denied", "timeout")
VALID_SOURCES = ("model", "rule", "unknown")


def _guard(task_id: str = ""):
    """Return a guard bound to one task or the global scope."""
    from modules.lazy_loop import Guard

    return Guard(task_id)


def _task_store():
    """Return a fresh task store."""
    from modules.lazy_loop import TaskStore

    return TaskStore()


def _gate(task_id: str = ""):
    """Return the asset gate bound to one task or the global scope."""
    from modules.lazy_loop import AssetGate

    return AssetGate(task_id)


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _tool_config_path():
    """Return the intercept tool-config store path."""
    return store_path("intercept_tool_config.json")


def _explicit_tools() -> list[str] | None:
    """Return the explicitly stored tool list, or None when never set."""
    path = _tool_config_path()
    if not path.exists():
        return None
    raw = load_json(path, {"enabled_tools": None})
    tools = raw.get("enabled_tools")
    if tools is None:
        return None
    return [str(item) for item in tools if str(item).strip()][:MAX_TOOL_CONFIG]


def tool_enabled(tool: str) -> bool:
    """Return whether a tool enters the user intercept rule system."""
    explicit = _explicit_tools()
    if explicit is None:
        return True
    if "*" in explicit or "all" in explicit:
        return True
    return str(tool or "").strip().lower() in {item.lower() for item in explicit}


def get_tool_config() -> dict:
    """Return configured tool names that enter the intercept rule system."""
    explicit = _explicit_tools()
    return {"enabled_tools": list(explicit if explicit is not None else DEFAULT_ENABLED_TOOLS), "configured": explicit is not None}


def set_tool_config(tools: list) -> dict:
    """Persist the global tool-name allowlist for intercept rule evaluation."""
    if not isinstance(tools, list):
        raise ValueError("enabled_tools must be a list")
    cleaned: list[str] = []
    for raw in tools:
        name = str(raw or "").strip()[:80]
        if name and name not in cleaned:
            cleaned.append(name)
    if len(cleaned) > MAX_TOOL_CONFIG:
        raise ValueError(f"enabled_tools must contain at most {MAX_TOOL_CONFIG} entries")
    save_json(_tool_config_path(), {"enabled_tools": cleaned, "updated": _now()})
    return {"ok": True, "enabled_tools": cleaned}


def get_judge_config(task_id: str = "") -> dict:
    """Return effective judge config for one task or global scope."""
    guard = _guard(task_id)
    config = dict(guard.judge or {})
    config.setdefault("enabled", False)
    config.setdefault("fail_action", "deny")
    config.setdefault("ask_timeout_action", "deny")
    config.setdefault("ask_timeout_seconds", 0)
    config.setdefault("profile_id", 0)
    config.setdefault("model", "")
    config.setdefault("prompt", "")
    return config


def set_judge_config(body: dict, task_id: str = "") -> dict:
    """Validate and persist judge configuration."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    fail_action = str(body.get("fail_action", "deny") or "deny").lower()
    if fail_action not in ("allow", "ask", "deny"):
        raise ValueError("fail_action must be allow, ask or deny")
    timeout_action = str(body.get("ask_timeout_action", body.get("timeout_action", "deny")) or "deny").lower()
    if timeout_action not in ("allow", "deny"):
        raise ValueError("ask_timeout_action must be allow or deny")
    extra: dict[str, Any] = {}
    for key in ("model", "profile_id", "prompt", "ask_timeout_seconds", "ask_timeout_action"):
        if key in body:
            extra[key] = body.get(key)
    extra["ask_timeout_action"] = timeout_action
    guard = _guard(task_id)
    config = guard.set_judge(bool(body.get("enabled", False)), fail_action, **extra)
    return {"ok": True, "judge": config}


def judge_usage(days: int = 30) -> dict:
    """Return cumulative + daily fallback-judge token usage."""
    days = max(1, min(365, int(days or 30)))
    cutoff = _now() - days * 86400
    empty = {"days": days, "calls": 0, "ok": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0, "daily": []}
    try:
        from modules.loop import llm_metrics
        from modules.loop.state_db import thread_connection

        conn = thread_connection()
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'llm_runtime'").fetchone()
        if not exists:
            return empty
        rows = conn.execute(
            "SELECT lane, ts, ok, prompt_tokens, output_tokens FROM llm_runtime WHERE ts >= ? AND lane = 'judge'",
            (cutoff,),
        ).fetchall()
        _ = llm_metrics
    except Exception:
        return empty
    calls = len(rows)
    ok = sum(1 for r in rows if int(r["ok"] or 0))
    prompt = sum(int(r["prompt_tokens"] or 0) for r in rows)
    output = sum(int(r["output_tokens"] or 0) for r in rows)
    buckets: dict[str, dict] = {}
    for row in rows:
        day = time.strftime("%Y-%m-%d", time.localtime(float(row["ts"] or 0.0)))
        bucket = buckets.setdefault(day, {"date": day, "calls": 0, "ok": 0, "prompt_tokens": 0, "output_tokens": 0})
        bucket["calls"] += 1
        bucket["ok"] += int(row["ok"] or 0)
        bucket["prompt_tokens"] += int(row["prompt_tokens"] or 0)
        bucket["output_tokens"] += int(row["output_tokens"] or 0)
    return {
        "days": days,
        "calls": calls,
        "ok": ok,
        "failed": max(0, calls - ok),
        "prompt_tokens": prompt,
        "output_tokens": output,
        "total_tokens": prompt + output,
        "daily": [buckets[key] for key in sorted(buckets)],
    }


def _parse_expires(value) -> float:
    """Parse an optional epoch/second or ISO-8601 expiry to epoch seconds."""
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    except ValueError:
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError("expires_at must be ISO-8601 or epoch seconds") from exc


def validate_asset_rule(kind: str, pattern: str) -> str:
    """Validate and trim an asset rule pattern for its kind."""
    clean = str(pattern or "").strip()
    if not clean:
        raise ValueError("pattern is required")
    if kind not in VALID_ASSET_KINDS:
        raise ValueError(f"kind must be one of {VALID_ASSET_KINDS}")
    if kind == "exact_ip":
        try:
            ipaddress.ip_address(clean)
        except ValueError as exc:
            raise ValueError(f"exact_ip must be a valid IP address: {clean}") from exc
    if kind == "cidr":
        try:
            ipaddress.ip_network(clean, strict=False)
        except ValueError as exc:
            raise ValueError(f"cidr must be a valid network: {clean}") from exc
    return clean[:MAX_RULE_TEXT]


def _asset_rule_row(rule: dict, *, scope: str, action: str) -> dict:
    """Serialize one asset gate rule with active state."""
    active = _gate_active(rule)
    return {
        "id": int(rule.get("id", 0) or 0),
        "enabled": bool(rule.get("enabled", True)),
        "kind": str(rule.get("kind", "")),
        "pattern": str(rule.get("pattern", "")),
        "note": str(rule.get("note", "")),
        "action": str(rule.get("action", action) or action),
        "scope": scope,
        "expires_at": float(rule.get("expires_at", 0.0) or 0.0),
        "active": active,
        "created": float(rule.get("created", 0.0) or 0.0),
    }


def _gate_active(rule: dict, now: float | None = None) -> bool:
    """Return whether an asset rule is enabled and not expired."""
    if not rule.get("enabled", True):
        return False
    expiry = float(rule.get("expires_at", 0.0) or 0.0)
    return expiry <= 0.0 or expiry > (_now() if now is None else float(now))


def list_asset_rules(task_id: str = "") -> list[dict]:
    """List global asset rules (task_id empty) or task-level block/allow rules."""
    gate = _gate(task_id)
    payload = gate.list()
    rows: list[dict] = []
    if not task_id:
        for rule in payload.get("global_block", []):
            rows.append(_asset_rule_row(rule, scope="global", action="block"))
        return rows
    for rule in payload.get("block", []):
        rows.append(_asset_rule_row(rule, scope="task", action="block"))
    for rule in payload.get("allow", []):
        rows.append(_asset_rule_row(rule, scope="task", action="allow"))
    return rows


def _require_task(task_id: str) -> None:
    """Raise KeyError when the task does not exist."""
    if _task_store().get(str(task_id or "")) is None:
        raise KeyError(f"unknown task: {task_id}")


def create_asset_rule(body: dict, task_id: str = "") -> dict:
    """Create one global or task-level asset rule."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    if task_id:
        _require_task(task_id)
    kind = str(body.get("kind", "") or "").strip()
    pattern = validate_asset_rule(kind, str(body.get("pattern", "") or ""))
    action = str(body.get("action", "block") or "block").strip().lower()
    if action not in ("block", "allow"):
        raise ValueError("action must be block or allow")
    if not task_id and action == "allow":
        raise ValueError("allow rules require a task")
    enabled = bool(body.get("enabled", True))
    expires_at = _parse_expires(body.get("expires_at"))
    gate = _gate(task_id)
    rule = gate.add(kind, pattern, str(body.get("note", "") or "")[:200], action=action, expires_at=expires_at)
    if not enabled:
        gate.set_enabled(int(rule["id"]), action if task_id else "block", False)
        rule["enabled"] = False
    return _asset_rule_row(rule, scope="task" if task_id else "global", action=action)


def _locate_asset_rule(task_id: str, rule_id: int) -> tuple[dict, str]:
    """Find one asset rule and its action in the correct scope."""
    gate = _gate(task_id)
    payload = gate.list()
    keys = ("block", "allow") if task_id else ("global_block",)
    for key in keys:
        for rule in payload.get(key, []) or []:
            if int(rule.get("id", 0) or 0) == int(rule_id):
                action = "allow" if key == "allow" else "block"
                return dict(rule), action
    raise KeyError(f"unknown asset rule: {rule_id}")


def update_asset_rule(task_id: str, rule_id: int, body: dict) -> dict:
    """Update one asset rule in place."""
    if task_id:
        _require_task(task_id)
    old, action = _locate_asset_rule(task_id, rule_id)
    if not task_id and "action" in body and str(body.get("action")) != "block":
        raise ValueError("global rules must be block")
    kind = str(body.get("kind", old.get("kind", "")) or "").strip()
    pattern = validate_asset_rule(kind, str(body.get("pattern", old.get("pattern", "")) or ""))
    expires_at = _parse_expires(body.get("expires_at", old.get("expires_at", 0.0)))
    enabled = bool(body.get("enabled", old.get("enabled", True)))
    gate = _gate(task_id)
    updated = gate.update(
        int(rule_id),
        kind,
        pattern,
        str(body.get("note", old.get("note", "")) or "")[:200],
        action=action,
        enabled=enabled,
        expires_at=expires_at,
    )
    return _asset_rule_row(updated, scope="task" if task_id else "global", action=action)


def delete_asset_rule(task_id: str, rule_id: int) -> bool:
    """Delete one asset rule."""
    if task_id:
        _require_task(task_id)
    _, action = _locate_asset_rule(task_id, rule_id)
    return _gate(task_id).remove(int(rule_id), action=action)


def toggle_asset_rule(task_id: str, rule_id: int, enabled: bool) -> dict:
    """Enable/disable one asset rule."""
    if task_id:
        _require_task(task_id)
    _, action = _locate_asset_rule(task_id, rule_id)
    changed = _gate(task_id).set_enabled(int(rule_id), action, bool(enabled))
    if not changed:
        raise KeyError(f"unknown asset rule: {rule_id}")
    return {"ok": True, "enabled": bool(enabled)}


def global_asset_rule_routes() -> dict:
    """Compatibility marker for surface discovery (no state)."""
    return {"routes": ("/api/asset-intercept/rules", "/api/loop/asset-rules")}


def _history_rows(task_id: str = "", limit: int = 5000) -> list[dict]:
    """Read guard audit rows for one task or every task."""
    rows: list[dict] = []
    task_ids = [task_id] if task_id else [str(r.get("task_id", "")) for r in _task_store().list()]
    seen: set[str] = set()
    for current in task_ids:
        if not current or current in seen:
            continue
        seen.add(current)
        try:
            audit = _guard(current).audit(limit=limit)
        except Exception:
            audit = []
        for index, entry in enumerate(audit, start=1):
            row = dict(entry)
            row["task_id"] = current
            row["id"] = index
            rows.append(row)
    if not task_id:
        try:
            for index, entry in enumerate(_guard("").audit(limit=limit), start=1):
                row = dict(entry)
                row["task_id"] = ""
                row["id"] = index
                rows.append(row)
        except Exception:
            pass
    return rows


def _decision_status(entry: dict) -> str:
    """Map a guard action/source row onto the operator approval status."""
    action = str(entry.get("action", "") or "").lower()
    if action == "allow":
        return "allowed"
    if action == "deny":
        return "denied"
    if action == "ask":
        if entry.get("timeout"):
            return "timeout"
        return "pending"
    return "pending"


def _decision_source(entry: dict) -> str:
    """Classify whether a decision came from a rule, the model or unknown."""
    source = str(entry.get("source", "") or "").lower()
    if source in ("rule", "guard"):
        return "rule"
    if source in ("llm_judge", "fail_policy", "model", "judge"):
        return "model"
    return "unknown"


def _history_public(entry: dict) -> dict:
    """Serialize one audit row for the history API."""
    row = dict(entry)
    row["status"] = _decision_status(entry)
    row["decision_source"] = _decision_source(entry)
    row["tool_use_id"] = str(entry.get("tool_use_id", "") or "")
    row["message"] = str(entry.get("reason", "") or "")
    return row


def intercept_history(
    task_id: str = "",
    *,
    status: str = "",
    decision_source: str = "",
    query: str = "",
    page: int = 1,
    size: int = 20,
) -> dict:
    """Return filtered approval history with pagination."""
    status = str(status or "").strip().lower()
    if status and status not in VALID_STATUS:
        raise ValueError("status must be pending, allowed, denied or timeout")
    source = str(decision_source or "").strip().lower()
    if source and source not in VALID_SOURCES:
        raise ValueError("decision_source must be model, rule or unknown")
    if task_id:
        _require_task(task_id)
    rows = _history_rows(task_id)
    out = []
    for entry in rows:
        public = _history_public(entry)
        if status and public["status"] != status:
            continue
        if source and public["decision_source"] != source:
            continue
        if query:
            needle = query.lower()
            haystack = " ".join(
                str(public.get(key, "") or "") for key in ("command", "reason", "tool", "tool_use_id")
            ).lower()
            if needle not in haystack:
                continue
        out.append(public)
    out.reverse()
    total = len(out)
    page = max(1, int(page or 1))
    size = max(1, min(100, int(size or 20)))
    start = (page - 1) * size
    if not task_id and not status and not source and not query and page == 1 and size == 20 and not out:
        return {"items": [], "total": 0, "page": 1, "page_size": 20}
    return {"items": out[start : start + size], "total": total, "page": page, "page_size": size}


def _history_entry(task_id: str, entry_id: int) -> dict:
    """Resolve one history row by its per-scope id."""
    if int(entry_id) <= 0:
        raise ValueError("bad approval id")
    rows = _history_rows(task_id)
    if int(entry_id) > len(rows):
        raise KeyError("approval not found")
    return rows[int(entry_id) - 1]


def intercept_detail(task_id: str, entry_id: int) -> dict:
    """Return one history row plus linked execution context when available."""
    entry = _history_entry(task_id, entry_id)
    public = _history_public(entry)
    detail = {"approval": public, **public}
    tool_use_id = str(entry.get("tool_use_id", "") or "")
    if tool_use_id:
        try:
            detail["lookup"] = _guard(task_id).lookup(tool_use_id)
        except Exception:
            detail["lookup"] = {}
    return detail


def intercept_execution(task_id: str, entry_id: int) -> dict:
    """Return the original call and paired result for one approval entry."""
    entry = _history_entry(task_id, entry_id)
    tool_use_id = str(entry.get("tool_use_id", "") or "")
    if not tool_use_id:
        raise KeyError("execution unavailable")
    try:
        lookup = _guard(task_id).lookup(tool_use_id)
    except KeyError as exc:
        raise KeyError("approval execution not found") from exc
    return {
        "task_id": task_id,
        "tool_use_id": tool_use_id,
        "items": [row for row in (lookup.get("activity") or []) if isinstance(row, dict)],
        "audit": lookup.get("audit"),
        "intercept": lookup.get("intercept"),
        "traffic": lookup.get("traffic"),
        "activity": lookup.get("activity") or [],
    }


def pending_list(task_id: str = "") -> list[dict]:
    """Return pending intercept asks for one task or all tasks."""
    from modules.lazy_loop import InterceptQueue

    if task_id:
        _require_task(task_id)
        return InterceptQueue(task_id).pending()
    out = []
    for record in _task_store().list():
        current = str(record.get("task_id", "") or "")
        if not current:
            continue
        for item in InterceptQueue(current).pending():
            out.append({**item, "task_id": current})
    return out


def list_rules(task_id: str = "") -> list[dict]:
    """Return global or task-level intercept rules with active state."""
    if task_id:
        _require_task(task_id)
    return _guard(task_id).list_rules()


def create_rule(body: dict, task_id: str = "") -> dict:
    """Create one intercept rule from the operator API."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    if task_id:
        _require_task(task_id)
    name = str(body.get("name", "") or "").strip()
    pattern = str(body.get("pattern", "") or "")
    if not pattern:
        raise ValueError("pattern is required")
    match_target = str(body.get("match_target", "tool_input") or "tool_input")
    match_type = str(body.get("match_type", "regex") or "regex")
    if match_target not in ("tool_input", "tool_name"):
        raise ValueError("match_target must be tool_input or tool_name")
    if match_type not in ("regex", "string"):
        raise ValueError("match_type must be regex or string")
    action = str(body.get("action", "ask") or "ask").strip().lower()
    if action not in ("allow", "ask", "deny"):
        raise ValueError("action must be allow, ask or deny")
    expires_at = _parse_expires(body.get("expires_at"))
    return _guard(task_id).add_rule(
        pattern,
        action,
        reason=str(body.get("message", body.get("reason", "")) or ""),
        priority=int(body.get("priority", 0) or 0),
        kind=str(body.get("kind", "argv_prefix" if match_type == "argv_prefix" else "regex") or "regex"),
        name=name,
        match_target=match_target,
        match_type="argv_prefix" if match_type == "argv_prefix" else match_type,
        message=str(body.get("message", "") or ""),
        enabled=bool(body.get("enabled", True)),
        expires_at=expires_at,
        timeout_enabled=bool(body.get("timeout_enabled", False)),
        timeout_seconds=int(body.get("timeout_seconds", 0) or 0),
        timeout_action=str(body.get("timeout_action", "deny") or "deny"),
    )


def update_rule(task_id: str, rule_id, body: dict) -> dict:
    """Update one intercept rule by id."""
    if task_id:
        _require_task(task_id)
    values = dict(body or {})
    if "expires_at" in values:
        values["expires_at"] = _parse_expires(values.get("expires_at"))
    if "message" in values and "reason" not in values:
        values["reason"] = values["message"]
    return _guard(task_id).update_rule(rule_id, values)


def delete_rule(task_id: str, rule_id) -> bool:
    """Delete one intercept rule by id."""
    if task_id:
        _require_task(task_id)
    return _guard(task_id).delete_rule(rule_id)


def toggle_rule(task_id: str, rule_id, enabled: bool) -> dict:
    """Enable/disable one intercept rule."""
    if task_id:
        _require_task(task_id)
    return _guard(task_id).toggle_rule(rule_id, enabled)


__all__ = [
    "DEFAULT_ENABLED_TOOLS",
    "create_asset_rule",
    "create_rule",
    "delete_asset_rule",
    "delete_rule",
    "get_judge_config",
    "get_tool_config",
    "intercept_detail",
    "intercept_execution",
    "intercept_history",
    "judge_usage",
    "list_asset_rules",
    "list_rules",
    "pending_list",
    "set_judge_config",
    "set_tool_config",
    "toggle_asset_rule",
    "toggle_rule",
    "tool_enabled",
    "update_asset_rule",
    "update_rule",
    "validate_asset_rule",
]
