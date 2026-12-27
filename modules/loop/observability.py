"""Read-only observability for the operator console.

Aggregates the existing ledgers instead of introducing new storage:
token usage from the shared SQLite ledger, commands/tools from traffic and
guard audit rows, LLM runtime from the pool/metrics modules, built-in tool
bindings from ``tool_registry``/``ToolCatalog`` and skill inventory/usage
from the skills directory plus ``skill_usage``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from modules.loop.paths import load_json, save_json, store_path

LLM_RETRY_DEFAULT = {
    "connect": {"attempts": 2, "interval_sec": 1.0},
    "empty": {"attempts": 2, "interval_sec": 0.5},
    "stream": {"attempts": 2, "interval_sec": 1.0},
    "breaker": {"attempts": 3, "interval_sec": 60.0},
    "intent": {"attempts": 2, "interval_sec": 2.0},
}


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _task_ids() -> list[str]:
    """Return every task id known to the store."""
    from modules.lazy_loop import TaskStore

    return [str(row.get("task_id", "")) for row in TaskStore().list() if row.get("task_id")]


def _require_task(task_id: str) -> None:
    """Raise KeyError for an unknown task."""
    from modules.lazy_loop import TaskStore

    if TaskStore().get(str(task_id or "")) is None:
        raise KeyError(f"unknown task: {task_id}")


def _token_conn():
    """Return the token ledger connection, creating its schema."""
    from modules.lazy_loop import TokenLedger

    ledger = TokenLedger()
    return ledger._conn()


def token_stats(task_id: str = "") -> dict:
    """Return token usage totals and daily/member breakdown."""
    if task_id:
        _require_task(task_id)
    try:
        conn = _token_conn()
        where = ""
        args: tuple = ()
        if task_id:
            where = " WHERE task_id = ?"
            args = (task_id,)
        total = conn.execute(
            "SELECT COUNT(*) AS rows, COALESCE(SUM(prompt_tokens),0) AS prompt, "
            "COALESCE(SUM(completion_tokens),0) AS completion FROM token_usage" + where,
            args,
        ).fetchone()
        by_member = [
            dict(row)
            for row in conn.execute(
                "SELECT member, COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, "
                "COALESCE(SUM(completion_tokens),0) AS completion_tokens FROM token_usage"
                + where
                + " GROUP BY member ORDER BY prompt_tokens DESC, member ASC",
                args,
            ).fetchall()
        ]
        by_task = [
            dict(row)
            for row in conn.execute(
                "SELECT task_id, COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, "
                "COALESCE(SUM(completion_tokens),0) AS completion_tokens FROM token_usage"
                + where
                + " GROUP BY task_id ORDER BY prompt_tokens DESC LIMIT 100",
                args,
            ).fetchall()
        ]
        daily = [
            dict(row)
            for row in conn.execute(
                "SELECT date(ts, 'unixepoch', 'localtime') AS day, COUNT(*) AS calls, "
                "COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, "
                "COALESCE(SUM(completion_tokens),0) AS completion_tokens FROM token_usage"
                + where
                + " GROUP BY day ORDER BY day ASC",
                args,
            ).fetchall()
        ]
        rows = int(total["rows"] or 0)
        prompt = int(total["prompt"] or 0)
        completion = int(total["completion"] or 0)
        return {
            "task_id": task_id,
            "rows": rows,
            "prompt": prompt,
            "completion": completion,
            "total": prompt + completion,
            "prompt_tokens": prompt,
            "output_tokens": completion,
            "by_member": by_member,
            "by_task": by_task,
            "daily": daily,
        }
    except Exception:
        return {"task_id": task_id, "rows": 0, "prompt": 0, "completion": 0, "total": 0, "prompt_tokens": 0, "output_tokens": 0, "by_member": [], "by_task": [], "daily": []}


def token_daily(days: int = 30, task_id: str = "") -> dict:
    """Return token usage grouped by day for a bounded lookback."""
    stats = token_stats(task_id)
    days = max(1, min(365, int(days or 30)))
    cutoff = time.strftime("%Y-%m-%d", time.localtime(_now() - days * 86400))
    daily = [row for row in stats["daily"] if str(row.get("day", "")) >= cutoff]
    return {"task_id": task_id, "days": days, "daily": daily, "total": sum(int(r.get("prompt_tokens", 0) or 0) + int(r.get("completion_tokens", 0) or 0) for r in daily)}


def conversation_tokens(task_id: str = "") -> dict:
    """Return token usage grouped by task and intent (conversation scope)."""
    if task_id:
        _require_task(task_id)
    try:
        conn = _token_conn()
        where = " WHERE task_id = ?" if task_id else ""
        args = (task_id,) if task_id else ()
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT task_id, intent_id, COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS prompt_tokens, "
                "COALESCE(SUM(completion_tokens),0) AS completion_tokens FROM token_usage"
                + where
                + " GROUP BY task_id, intent_id ORDER BY prompt_tokens DESC LIMIT 500",
                args,
            ).fetchall()
        ]
        for row in rows:
            row["total_tokens"] = int(row.get("prompt_tokens", 0) or 0) + int(row.get("completion_tokens", 0) or 0)
        return {"task_id": task_id, "rows": rows, "total": len(rows)}
    except Exception:
        return {"task_id": task_id, "rows": [], "total": 0}


def _command_rows(task_id: str = "", limit: int = 200, query: str = "") -> list[dict]:
    """Collect recent commands/tools from traffic and guard audit rows."""
    from modules.lazy_loop import Guard, TrafficLog

    limit = max(1, min(1000, int(limit or 200)))
    needle = str(query or "").strip().lower()
    task_ids = [task_id] if task_id else _task_ids()
    rows: list[dict] = []
    for current in task_ids:
        if not current:
            continue
        try:
            for record in TrafficLog(current).read(500):
                command = str(record.get("command", "") or "")
                rows.append(
                    {
                        "task_id": current,
                        "ts": float(record.get("ts", 0.0) or 0.0),
                        "tool": str(record.get("kind", "bash") or "bash"),
                        "command": command[:500],
                        "status": "completed",
                        "digest": str(record.get("digest", "") or ""),
                        "source": "traffic",
                        "output_preview": str(record.get("preview", "") or "")[:300],
                    }
                )
        except Exception:
            pass
        try:
            for entry in Guard(current).audit(limit=500):
                rows.append(
                    {
                        "task_id": current,
                        "ts": float(entry.get("ts", 0.0) or 0.0),
                        "tool": str(entry.get("tool", "") or ""),
                        "command": str(entry.get("command", "") or "")[:500],
                        "status": str(entry.get("action", "") or ""),
                        "digest": "",
                        "source": "guard",
                        "reason": str(entry.get("reason", "") or "")[:300],
                        "tool_use_id": str(entry.get("tool_use_id", "") or ""),
                    }
                )
        except Exception:
            pass
    if needle:
        rows = [
            r
            for r in rows
            if needle
            in (str(r.get("command", "")) + " " + str(r.get("tool", "")) + " " + str(r.get("reason", ""))).lower()
        ]
    rows.sort(key=lambda r: -float(r.get("ts", 0.0) or 0.0))
    return rows[:limit]


def commands(task_id: str = "", limit: int = 200, query: str = "") -> dict:
    """Return recent traffic/guard command rows."""
    if task_id:
        _require_task(task_id)
    rows = _command_rows(task_id, limit=limit, query=query)
    return {"commands": rows, "total": len(rows)}


def command_stats(task_id: str = "") -> dict:
    """Aggregate command/tool usage by program name and tool."""
    if task_id:
        _require_task(task_id)
    rows = _command_rows(task_id, limit=1000)
    by_program: dict[str, dict] = {}
    by_tool: dict[str, int] = {}
    for row in rows:
        command = str(row.get("command", "") or "").strip()
        program = command.split()[0] if command else (str(row.get("tool", "")) or "unknown")
        program = os.path.basename(program)[:80]
        bucket = by_program.setdefault(program, {"command": program, "calls": 0, "last_ts": 0.0})
        bucket["calls"] += 1
        bucket["last_ts"] = max(bucket["last_ts"], float(row.get("ts", 0.0) or 0.0))
        tool = str(row.get("tool", "") or "unknown")
        by_tool[tool] = by_tool.get(tool, 0) + 1
    programs = sorted(by_program.values(), key=lambda r: (-r["calls"], -r["last_ts"]))[:200]
    return {"task_id": task_id, "total": len(rows), "by_program": programs, "by_tool": dict(sorted(by_tool.items()))}


def _tool_catalog():
    """Return the persisted ToolCatalog binding store."""
    from modules.loop.stores import ToolCatalog

    return ToolCatalog()


def _tool_overrides() -> dict:
    """Return persisted built-in tool overrides."""
    return load_json(store_path("tools_admin.json"), {"tools": {}}).get("tools", {}) or {}


def _save_tool_overrides(tools: dict) -> None:
    """Persist built-in tool overrides."""
    save_json(store_path("tools_admin.json"), {"tools": dict(tools)})


def list_tools() -> dict:
    """Return built-in tools with bindings/overrides plus custom tools."""
    from modules.loop import tool_registry

    catalog = _tool_catalog()
    overrides = _tool_overrides()
    rows = []
    for seed in tool_registry.default_seeds():
        override = dict(overrides.get(seed.key, {}) or {})
        rows.append(
            {
                "key": seed.key,
                "name": seed.key,
                "description": override.get("description", seed.desc),
                "agents": override.get("agents", list(seed.agents)),
                "enabled": bool(override.get("enabled", True)),
                "deferred": bool(override.get("deferred", False)),
                "custom": False,
                "schema": seed.schema,
            }
        )
    try:
        from modules import custom_tools

        for entry in custom_tools.list_tools():
            rows.append({"key": entry.get("name", ""), "name": entry.get("name", ""), "description": entry.get("description", ""), "agents": entry.get("agents", []), "enabled": bool(entry.get("enabled", True)), "deferred": bool(entry.get("deferred", False)), "custom": True, "kind": entry.get("kind", ""), "target": entry.get("target", "")})
    except Exception:
        pass
    return {"tools": rows, "total": len(rows), "bindings": catalog.bindings()}


def update_tool(key: str, body: dict) -> dict:
    """Update built-in tool overrides (enabled/agents/deferred/description)."""
    from modules.loop import tool_registry

    key = str(key or "").strip()
    if not key:
        raise ValueError("tool key is required")
    if tool_registry.seed_schema(key) is None:
        try:
            from modules import custom_tools

            if custom_tools.get_tool(key) is not None:
                raise ValueError("custom tools are edited through /api/tools/custom")
        except ValueError:
            raise
        except Exception:
            pass
        raise KeyError(f"unknown tool: {key}")
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    overrides = _tool_overrides()
    current = dict(overrides.get(key, {}) or {})
    if "enabled" in body:
        current["enabled"] = bool(body.get("enabled"))
    if "deferred" in body:
        current["deferred"] = bool(body.get("deferred"))
    if "description" in body:
        current["description"] = str(body.get("description") or "")[:4000]
    if "agents" in body and isinstance(body.get("agents"), list):
        current["agents"] = [str(a).strip()[:80] for a in body["agents"] if str(a).strip()]
    if "bind" in body or "unbind" in body:
        catalog = _tool_catalog()
        for agent in body.get("bind", []) or []:
            catalog.bind(str(agent), key)
        for agent in body.get("unbind", []) or []:
            catalog.unbind(str(agent), key)
    overrides[key] = current
    _save_tool_overrides(overrides)
    return {"key": key, **current, "tool": next(t for t in list_tools()["tools"] if t["key"] == key)}


def reset_tool(key: str) -> dict:
    """Reset one built-in tool override to its seed defaults."""
    from modules.loop import tool_registry

    key = str(key or "").strip()
    if tool_registry.seed_schema(key) is None:
        raise KeyError(f"unknown tool: {key}")
    overrides = _tool_overrides()
    overrides.pop(key, None)
    _save_tool_overrides(overrides)
    return {"reset": True, "key": key}


def _skills_root() -> Path:
    """Return the repository skills directory."""
    return Path(__file__).resolve().parents[2] / "skills"


def _read_skill_meta(path: Path, name: str) -> dict:
    """Read minimal metadata from one skill directory."""
    skill_md = path / "SKILL.md"
    description = ""
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if line.strip().lower().startswith("description:"):
                description = line.split(":", 1)[1].strip()[:500]
                break
    except OSError:
        pass
    files = 0
    try:
        files = sum(1 for item in path.rglob("*") if item.is_file())
    except OSError:
        pass
    return {"name": name, "path": str(path), "description": description, "files": files, "has_skill_md": skill_md.is_file()}


def list_skills() -> dict:
    """Return filesystem skills plus usage summary."""
    root = _skills_root()
    rows = []
    try:
        for item in sorted(root.iterdir()):
            if item.is_dir() and not item.name.startswith(".") and item.name != "__pycache__":
                rows.append(_read_skill_meta(item, item.name))
    except OSError:
        rows = []
    try:
        from modules.loop import skill_usage

        summary = skill_usage.summary()
    except Exception:
        summary = {"calls": 0, "misses": 0}
    return {"skills": rows, "total": len(rows), "usage": summary}


def missing_skills() -> dict:
    """Return unresolved skill requests aggregated from the usage ledger."""
    from modules.loop import skill_usage

    return {"gaps": skill_usage.gaps(100), "summary": skill_usage.summary()}


def skill_usage_detail(name: str) -> dict:
    """Return recent usage rows for one skill."""
    from modules.loop import skill_usage

    rows = [row for row in skill_usage.rows(500) if str(row.get("skill", "")) == str(name)]
    return {"skill": name, "rows": rows, "calls": len(rows), "misses": sum(1 for r in rows if not int(r.get("found", 0) or 0))}


def llm_models() -> dict:
    """Return configured pool members and the local model profile."""
    members = []
    try:
        from modules.lazy_loop import LlmPool

        for member in LlmPool().members:
            members.append(
                {
                    "name": getattr(member, "name", ""),
                    "member_id": getattr(member, "member_id", ""),
                    "model": getattr(member, "model", ""),
                    "rank": getattr(member, "rank", 0),
                }
            )
    except Exception:
        members = []
    profile: dict = {}
    try:
        from modules.local_llm_profile import resolve

        resolved = resolve()
        profile = {"model": getattr(resolved, "model", ""), "host": getattr(resolved, "host", "")}
    except Exception:
        profile = {}
    models = list(members)
    if profile.get("model") and not any(m.get("model") == profile["model"] for m in models):
        models.append({"name": "local-profile", "member_id": "local-profile", "model": profile["model"], "rank": 0})
    return {"models": models, "members": members, "profile": profile, "total": len(models)}


def test_llm(prompt: str = "Reply with OK only.") -> dict:
    """Run a tiny completion through the configured pool."""
    clean = str(prompt or "Reply with OK only.").strip()[:500]
    try:
        from modules.lazy_loop import LlmPool

        pool = LlmPool()
        if not pool.members:
            return {"ok": False, "error": "no LLM members configured", "reply": ""}
        reply = pool.complete(clean, max_tokens=32) or ""
        return {"ok": bool(reply.strip()), "reply": reply[:500], "error": "" if reply.strip() else "empty response"}
    except Exception as exc:
        return {"ok": False, "reply": "", "error": str(exc)[:300]}


def llm_pool_status() -> dict:
    """Return pool members plus breaker health."""
    health_path = Path(os.environ.get("LAZYOWN_LLM_HEALTH_PATH", "") or "sessions/lazy/llm_health.json")
    health = load_json(health_path, {"failures": {}, "last_failure": {}, "hard_trip": {}, "tpd_trip": {}})
    data = llm_models()
    try:
        from modules.llm_pool import shared_registry

        registry = shared_registry()
        for member in data["members"]:
            name = str(member.get("name", "") or member.get("member_id", ""))
            member["healthy"] = bool(registry.healthy(name))
    except Exception:
        for member in data["members"]:
            member.setdefault("healthy", True)
    return {"members": data["members"], "health": health, "profile": data.get("profile", {})}


def reset_llm_pool(member_id: str = "") -> dict:
    """Reset one or every member's breaker."""
    try:
        from modules.llm_pool import shared_registry

        cleared = shared_registry().reset(str(member_id or "").strip())
        return {"cleared": int(cleared), "member_id": str(member_id or "")}
    except Exception as exc:
        return {"cleared": 0, "member_id": str(member_id or ""), "error": str(exc)[:200]}


def get_retry_policy() -> dict:
    """Return persisted LLM retry policy layered over defaults."""
    stored = load_json(store_path("llm_retry_policy.json"), {"policy": {}}).get("policy", {}) or {}
    policy = json.loads(json.dumps(LLM_RETRY_DEFAULT))
    for key, value in stored.items():
        if isinstance(value, dict) and isinstance(policy.get(key), dict):
            policy[key].update(value)
        else:
            policy[key] = value
    return policy


def save_retry_policy(body: dict) -> dict:
    """Validate and persist the LLM retry policy."""
    if not isinstance(body, dict):
        raise ValueError("invalid JSON")
    source = body.get("policy") if isinstance(body.get("policy"), dict) else body
    current = get_retry_policy()
    for key in ("connect", "empty", "stream", "breaker", "intent"):
        if key not in source:
            continue
        layer = source.get(key)
        if not isinstance(layer, dict):
            raise ValueError(f"{key} must be an object")
        target = current.setdefault(key, {})
        for field in ("attempts", "interval_sec"):
            if field in layer:
                value = layer[field]
                if field == "attempts":
                    target[field] = int(value)
                else:
                    target[field] = max(0.0, float(value))
    save_json(store_path("llm_retry_policy.json"), {"policy": current, "updated": _now()})
    return {"ok": True, "policy": current}


def llm_profiles() -> dict:
    """Return the local profile as the single managed LLM profile."""
    from modules.local_llm_profile import public as local_public

    profile = dict(local_public())
    profile.setdefault("id", "local")
    profile.setdefault("name", "local-profile")
    profile.setdefault("active", True)
    return {"profiles": [profile], "active": profile}


def save_llm_profile(body: dict) -> dict:
    """Update the local profile through its validated patch writer."""
    from modules.local_llm_profile import save_patch

    patch = body.get("profile") if isinstance(body.get("profile"), dict) else body
    if not isinstance(patch, dict):
        raise ValueError("profile patch must be an object")
    save_patch(patch)
    return llm_profiles()


def llm_profile_action(action: str, profile_id: str = "local") -> dict:
    """Handle profile activate/delete actions (single local profile)."""
    if str(profile_id) not in ("local", "local-profile", "default"):
        raise KeyError(f"unknown profile: {profile_id}")
    if action == "activate":
        return {"ok": True, "active": "local"}
    if action == "delete":
        raise ValueError("the local profile cannot be deleted; edit it instead")
    raise ValueError("action must be activate|delete")


def llm_records_by_model(task_id: str = "") -> dict:
    """Aggregate raw LLM session counts/tokens by model."""
    try:
        from modules.lazy_loop import LlmPool

        records = LlmPool().raw_records(500, task_id=task_id)
    except Exception:
        records = []
    buckets: dict[str, dict] = {}
    for record in records:
        model = str(record.get("model", "") or "unknown")
        bucket = buckets.setdefault(model, {"model": model, "calls": 0, "prompt_chars": 0, "reply_chars": 0})
        bucket["calls"] += 1
        bucket["prompt_chars"] += len(str(record.get("prompt", "") or ""))
        bucket["reply_chars"] += len(str(record.get("reply", "") or ""))
        bucket["prompt_tokens"] = bucket["prompt_chars"] // 4
        bucket["output_tokens"] = bucket["reply_chars"] // 4
    return {"models": sorted(buckets.values(), key=lambda r: -r["calls"]), "task_id": task_id}


__all__ = [
    "LLM_RETRY_DEFAULT",
    "command_stats",
    "commands",
    "conversation_tokens",
    "get_retry_policy",
    "list_skills",
    "list_tools",
    "llm_models",
    "llm_pool_status",
    "llm_profile_action",
    "llm_profiles",
    "llm_records_by_model",
    "missing_skills",
    "reset_llm_pool",
    "reset_tool",
    "save_llm_profile",
    "save_retry_policy",
    "skill_usage_detail",
    "test_llm",
    "token_daily",
    "token_stats",
    "update_tool",
]
