"""Upstream MCP server registry with discovery cache and invocation.

Servers are persisted locally (stdio command or HTTP/SSE endpoint), validated
before any connection, and their tool catalogues are cached with a TTL so the
console and agents do not respawn or re-query upstream servers on every read.
Tools are exposed to agents as ``mcp__<server>__<tool>``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from core.atomic_store import update_json
from modules.loop.paths import load_json, store_path

TRANSPORTS = ("stdio", "http", "sse")
DEFAULT_TIMEOUT_SEC = 20.0
DEFAULT_CACHE_TTL_SEC = 300.0
MIN_TIMEOUT_SEC = 1.0
MAX_TIMEOUT_SEC = 120.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_TOOLS = 500
MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_SECRET_KEY_RE = re.compile(r"(?i)(token|secret|password|passwd|key|authorization|cookie)")
_LOCK = threading.Lock()


class MCPError(RuntimeError):
    """Raised when an upstream MCP server cannot be reached or answers badly."""


def _now() -> float:
    """Return current epoch seconds."""
    return time.time()


def _store_file():
    """Return the persisted server registry path."""
    return store_path("mcp_servers.json")


def _slug(value: str) -> str:
    """Return a safe server identifier."""
    text = str(value or "").strip()
    clean = re.sub(r"[^A-Za-z0-9_.-]", "-", text)[:80].strip("-.")
    if not clean or not SERVER_ID_RE.match(clean):
        raise ValueError("invalid MCP server id")
    return clean


def _mask_value(key: str, value: Any) -> Any:
    """Mask secret-like configuration values before returning them."""
    if _SECRET_KEY_RE.search(str(key or "")):
        return "***" if str(value or "") else ""
    return value


def _mask_mapping(mapping: dict | None) -> dict[str, Any]:
    """Mask secret values in an env/header mapping."""
    return {str(k): _mask_value(str(k), v) for k, v in dict(mapping or {}).items()}


def _public(record: dict[str, Any], include_secrets: bool = False) -> dict[str, Any]:
    """Return a response-safe copy of one server record."""
    out = {
        key: value
        for key, value in dict(record or {}).items()
        if key not in ("env", "headers")
    }
    if include_secrets:
        out["env"] = dict(record.get("env") or {})
        out["headers"] = dict(record.get("headers") or {})
    else:
        out["env"] = _mask_mapping(record.get("env"))
        out["headers"] = _mask_mapping(record.get("headers"))
        out["env_keys"] = sorted((record.get("env") or {}).keys())
        out["header_keys"] = sorted((record.get("headers") or {}).keys())
    return out


def _doc() -> dict[str, Any]:
    """Load the registry document."""
    raw = load_json(_store_file(), {"servers": []})
    if not isinstance(raw, dict):
        return {"servers": []}
    if not isinstance(raw.get("servers"), list):
        raw["servers"] = []
    return raw


def _update(mutate) -> Any:
    """Run one locked registry mutation."""
    box: dict[str, Any] = {}

    def _apply(doc: dict) -> None:
        doc.setdefault("servers", [])
        box["value"] = mutate(doc)

    with _LOCK:
        update_json(_store_file(), _apply, {"servers": []})
    return box.get("value")


def normalize_server(data: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and normalize one server configuration mapping.

    Raises:
        ValueError: Transport, identifier, command or URL is invalid.
    """
    source = dict(existing or {})
    source.update({k: v for k, v in dict(data or {}).items() if v is not None})
    raw_name = str(source.get("name", "") or source.get("id", "") or "").strip()
    server_id = _slug(str(source.get("id", "") or "").strip() or raw_name)
    name = str(source.get("name", "") or server_id).strip()[:120] or server_id
    transport = str(source.get("transport", "stdio") or "stdio").strip().lower()
    if transport not in TRANSPORTS:
        raise ValueError(f"unknown MCP transport: {transport}")
    command = str(source.get("command", "") or "").strip()
    url = str(source.get("url", "") or "").strip()
    if transport == "stdio":
        if not command:
            raise ValueError("stdio MCP server requires a command")
    else:
        if not url:
            raise ValueError(f"{transport} MCP server requires a URL")
        if not re.match(r"^https?://", url, re.IGNORECASE):
            raise ValueError("MCP URL must use http or https")
    raw_args = source.get("args", [])
    if isinstance(raw_args, str):
        args = shlex.split(raw_args) if raw_args.strip() else []
    elif isinstance(raw_args, (list, tuple)):
        args = [str(item)[:1000] for item in raw_args]
    else:
        args = []
    args = args[:200]
    env = {str(k): str(v)[:4000] for k, v in dict(source.get("env") or {}).items()}
    headers = {str(k): str(v)[:4000] for k, v in dict(source.get("headers") or {}).items()}
    try:
        timeout = float(source.get("timeout_sec", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SEC
    timeout = max(MIN_TIMEOUT_SEC, min(MAX_TIMEOUT_SEC, timeout))
    try:
        cache_ttl = float(source.get("cache_ttl_sec", DEFAULT_CACHE_TTL_SEC) or DEFAULT_CACHE_TTL_SEC)
    except (TypeError, ValueError):
        cache_ttl = DEFAULT_CACHE_TTL_SEC
    cache_ttl = max(0.0, min(86400.0, cache_ttl))
    return {
        **source,
        "id": server_id,
        "name": name,
        "transport": transport,
        "command": command[:1000],
        "args": args,
        "url": url[:2000],
        "env": env,
        "headers": headers,
        "enabled": bool(source.get("enabled", True)),
        "timeout_sec": timeout,
        "cache_ttl_sec": cache_ttl,
        "auto_discover": bool(source.get("auto_discover", True)),
        "description": str(source.get("description", "") or "")[:300],
        "updated": _now(),
        "created": float(source.get("created", _now()) or _now()),
        "tools": list(source.get("tools", []) or [])[:MAX_TOOLS],
        "tools_count": int(source.get("tools_count", len(source.get("tools", []) or [])) or 0),
        "last_discovery_at": float(source.get("last_discovery_at", 0.0) or 0.0),
        "last_error": str(source.get("last_error", "") or "")[:500],
        "status": str(source.get("status", "unknown") or "unknown")[:20],
    }


def list_servers(include_secrets: bool = False) -> list[dict[str, Any]]:
    """List registered MCP servers."""
    rows = [dict(item) for item in _doc().get("servers", []) if isinstance(item, dict)]
    rows.sort(key=lambda row: str(row.get("id", "")))
    return [_public(row, include_secrets=include_secrets) for row in rows]


def get_server(server_id: str, include_secrets: bool = True) -> dict[str, Any] | None:
    """Return one server record or None."""
    wanted = str(server_id or "").strip()
    for item in _doc().get("servers", []):
        if str(item.get("id", "")) == wanted or str(item.get("name", "")) == wanted:
            return dict(item) if include_secrets else _public(item)
    return None


def save_server(data: dict[str, Any], *, discover: bool = False) -> dict[str, Any]:
    """Create or update one MCP server record.

    Args:
        data: Server configuration fields.
        discover: Attempt tool discovery immediately after saving.

    Returns:
        Response-safe server record.
    """
    existing = None
    raw_id = str((data or {}).get("id", "") or "").strip()
    if raw_id:
        existing = get_server(raw_id, include_secrets=True)
    record = normalize_server(data, existing)

    def _apply(doc: dict) -> dict:
        servers = [item for item in doc.get("servers", []) if str(item.get("id", "")) != record["id"]]
        servers.append(record)
        servers.sort(key=lambda row: str(row.get("id", "")))
        doc["servers"] = servers
        return dict(record)

    saved = _update(_apply)
    if discover and saved.get("enabled"):
        try:
            discover_server(saved["id"], force=True)
        except MCPError:
            pass
    stored = get_server(saved["id"], include_secrets=False)
    return stored or _public(saved)


def remove_server(server_id: str) -> bool:
    """Delete one MCP server configuration."""
    wanted = str(server_id or "").strip()

    def _apply(doc: dict) -> bool:
        before = len(doc.get("servers", []))
        doc["servers"] = [item for item in doc.get("servers", []) if str(item.get("id", "")) != wanted]
        return len(doc["servers"]) < before

    return bool(_update(_apply))


def set_enabled(server_id: str, enabled: bool) -> dict[str, Any] | None:
    """Enable or disable one MCP server."""
    wanted = str(server_id or "").strip()

    def _apply(doc: dict) -> dict | None:
        for index, item in enumerate(doc.get("servers", [])):
            if str(item.get("id", "")) == wanted:
                item["enabled"] = bool(enabled)
                item["updated"] = _now()
                doc["servers"][index] = item
                return dict(item)
        return None

    updated = _update(_apply)
    return _public(updated) if updated else None


def _cache_fresh(record: dict[str, Any]) -> bool:
    """Return whether the cached catalogue is within its TTL."""
    ttl = float(record.get("cache_ttl_sec", DEFAULT_CACHE_TTL_SEC) or 0.0)
    if ttl <= 0:
        return False
    last = float(record.get("last_discovery_at", 0.0) or 0.0)
    return bool(last) and (_now() - last) <= ttl


def _normalize_tools(result: Any) -> list[dict[str, Any]]:
    """Normalize MCP tools/list output into cached tool records."""
    tools = []
    raw_list = result.get("tools", []) if isinstance(result, dict) else []
    for item in raw_list[:MAX_TOOLS]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "") or "").strip()
        if not name:
            continue
        schema = item.get("inputSchema") or item.get("input_schema") or {}
        if not isinstance(schema, dict):
            schema = {}
        tools.append(
            {
                "name": name[:200],
                "description": str(item.get("description", "") or "")[:1000],
                "input_schema": schema,
            }
        )
    return tools


def _rpc_headers(server: dict[str, Any], session_id: str = "") -> dict[str, str]:
    """Build HTTP request headers for an MCP endpoint."""
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    headers.update({str(k): str(v) for k, v in (server.get("headers") or {}).items()})
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    return headers


def _parse_rpc_body(body: bytes, content_type: str) -> Any:
    """Parse a JSON-RPC reply from JSON or SSE text."""
    text = body.decode("utf-8", errors="replace")
    if "text/event-stream" not in str(content_type or "").lower():
        try:
            return json.loads(text)
        except ValueError:
            pass
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            value = json.loads(payload)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    try:
        return json.loads(text)
    except ValueError as exc:
        raise MCPError("MCP endpoint returned non-JSON reply") from exc


def _http_rpc(server: dict[str, Any], messages: list[dict]) -> tuple[list[dict], str]:
    """POST JSON-RPC messages to an HTTP/SSE MCP endpoint."""
    url = str(server.get("url", "") or "")
    timeout = float(server.get("timeout_sec", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC)
    session_id = str(server.get("_session_id", "") or "")
    replies: list[dict] = []
    for message in messages:
        data = json.dumps(message, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, method="POST", headers=_rpc_headers(server, session_id))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                session_id = response.headers.get("Mcp-Session-Id", session_id) or session_id
                body = response.read(MAX_RESPONSE_BYTES)
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            detail = exc.read(400).decode("utf-8", "replace") if getattr(exc, "fp", None) else str(exc)
            raise MCPError(f"MCP HTTP {exc.code}: {detail[:200]}") from exc
        except Exception as exc:
            raise MCPError(f"MCP HTTP error: {exc}") from exc
        if message.get("id") is None:
            continue
        parsed = _parse_rpc_body(body, content_type)
        if isinstance(parsed, list):
            replies.extend(item for item in parsed if isinstance(item, dict))
        elif isinstance(parsed, dict):
            replies.append(parsed)
    return replies, session_id


def _stdio_rpc(server: dict[str, Any], messages: list[dict]) -> list[dict]:
    """Run JSON-RPC messages against a stdio MCP server in one bounded call."""
    command = str(server.get("command", "") or "").strip()
    if not command:
        raise MCPError("stdio MCP server requires a command")
    argv = [command, *[str(item) for item in (server.get("args") or [])]]
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in (server.get("env") or {}).items()})
    payload = "".join(json.dumps(message, ensure_ascii=False) + "\n" for message in messages)
    timeout = float(server.get("timeout_sec", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC)
    try:
        process = subprocess.Popen(  # noqa: S603 - argv from operator-configured registry, shell=False
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        raise MCPError(f"cannot start MCP server: {exc}") from exc
    try:
        stdout, stderr = process.communicate(payload, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        try:
            process.communicate(timeout=2)
        except Exception:
            pass
        raise MCPError(f"MCP stdio server timed out after {timeout:.0f}s") from exc
    replies: list[dict] = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and ("id" in value or "result" in value or "error" in value):
            replies.append(value)
    if not replies:
        detail = (stderr or "").strip()[:300]
        raise MCPError(f"MCP stdio server returned no JSON-RPC reply{': ' + detail if detail else ''}")
    return replies


def _rpc(server: dict[str, Any], messages: list[dict]) -> list[dict]:
    """Dispatch JSON-RPC messages through the configured transport."""
    transport = str(server.get("transport", "stdio") or "stdio").lower()
    if transport == "stdio":
        return _stdio_rpc(server, messages)
    if transport in ("http", "sse"):
        replies, session_id = _http_rpc(server, messages)
        if session_id:
            server["_session_id"] = session_id
        return replies
    raise MCPError(f"unknown MCP transport: {transport}")


def _initialize_messages() -> list[dict]:
    """Return initialize + initialized + tools/list JSON-RPC messages."""
    return [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "lazyown", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]


def _reply_for(replies: list[dict], request_id: int) -> dict[str, Any]:
    """Pick one JSON-RPC reply by id and raise on error."""
    for reply in replies:
        if reply.get("id") == request_id:
            if reply.get("error"):
                error = reply["error"]
                message = error.get("message") if isinstance(error, dict) else str(error)
                raise MCPError(f"MCP error: {message}")
            result = reply.get("result")
            return result if isinstance(result, dict) else {}
    raise MCPError(f"MCP server did not answer request {request_id}")


def discover_server(server_id: str, *, force: bool = False) -> dict[str, Any]:
    """Discover and cache one server's tool catalogue.

    Args:
        server_id: Registered server identifier.
        force: Bypass a fresh cache and query upstream.

    Returns:
        Dict with server, tools, cached flag and cache metadata.

    Raises:
        KeyError: Unknown server.
        MCPError: Upstream connection or protocol failure.
    """
    record = get_server(server_id, include_secrets=True)
    if record is None:
        raise KeyError(f"unknown MCP server: {server_id}")
    if not force and record.get("tools") and _cache_fresh(record):
        return {
            "server": _public(record),
            "tools": list(record.get("tools", [])),
            "cached": True,
            "last_discovery_at": record.get("last_discovery_at", 0.0),
            "cache_expires_at": float(record.get("last_discovery_at", 0.0) or 0.0)
            + float(record.get("cache_ttl_sec", DEFAULT_CACHE_TTL_SEC) or 0.0),
        }
    try:
        replies = _rpc(record, _initialize_messages())
        result = _reply_for(replies, 2)
        tools = _normalize_tools(result)
    except MCPError as exc:
        _set_discovery_error(str(record["id"]), str(exc))
        raise
    now = _now()

    def _apply(doc: dict) -> dict:
        for index, item in enumerate(doc.get("servers", [])):
            if str(item.get("id", "")) == str(record["id"]):
                item["tools"] = tools
                item["tools_count"] = len(tools)
                item["last_discovery_at"] = now
                item["last_error"] = ""
                item["status"] = "ok"
                item["updated"] = now
                doc["servers"][index] = item
                return dict(item)
        return dict(record)

    stored = _update(_apply)
    return {
        "server": _public(stored),
        "tools": tools,
        "cached": False,
        "last_discovery_at": now,
        "cache_expires_at": now + float(record.get("cache_ttl_sec", DEFAULT_CACHE_TTL_SEC) or 0.0),
    }


def _set_discovery_error(server_id: str, error: str) -> None:
    """Persist a failed discovery status without discarding the cache."""
    def _apply(doc: dict) -> None:
        for index, item in enumerate(doc.get("servers", [])):
            if str(item.get("id", "")) == str(server_id):
                item["last_error"] = str(error)[:500]
                item["status"] = "error"
                item["updated"] = _now()
                doc["servers"][index] = item
                return

    try:
        _update(_apply)
    except Exception:
        return


def cached_tools(server_id: str = "") -> list[dict[str, Any]]:
    """Return cached tools for one server or all enabled servers."""
    wanted = str(server_id or "").strip()
    out: list[dict[str, Any]] = []
    for server in _doc().get("servers", []):
        sid = str(server.get("id", ""))
        if wanted and sid != wanted:
            continue
        if not wanted and not server.get("enabled", True):
            continue
        for tool in server.get("tools", []) or []:
            row = dict(tool)
            row["server"] = sid
            row["agent_name"] = f"mcp__{sid}__{tool.get('name', '')}"
            out.append(row)
    return out


def discover_all(*, force: bool = False) -> list[dict[str, Any]]:
    """Discover every enabled server, returning per-server outcomes."""
    results: list[dict[str, Any]] = []
    for server in _doc().get("servers", []):
        if not server.get("enabled", True):
            continue
        sid = str(server.get("id", ""))
        try:
            result = discover_server(sid, force=force)
            results.append({"id": sid, "ok": True, "tools": len(result.get("tools", [])), "cached": result.get("cached")})
        except Exception as exc:
            results.append({"id": sid, "ok": False, "error": str(exc)[:300]})
    return results


def call_tool(server_id: str, tool_name: str, arguments: dict | None = None) -> dict[str, Any]:
    """Invoke one upstream MCP tool and return its text/structured result."""
    record = get_server(server_id, include_secrets=True)
    if record is None:
        raise KeyError(f"unknown MCP server: {server_id}")
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "lazyown", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": str(tool_name or ""), "arguments": dict(arguments or {})},
        },
    ]
    replies = _rpc(record, messages)
    result = _reply_for(replies, 2)
    parts = []
    for item in result.get("content", []) or []:
        if isinstance(item, dict):
            if item.get("type") == "text" or "text" in item:
                parts.append(str(item.get("text", "")))
            elif item.get("type") == "resource":
                parts.append(str((item.get("resource") or {}).get("text", "")))
    text = "\n".join(part for part in parts if part) or json.dumps(result, ensure_ascii=False)
    return {
        "server": str(record.get("id", "")),
        "tool": str(tool_name),
        "is_error": bool(result.get("isError", False)),
        "text": text[:100000],
        "raw": result,
    }


def agent_tool_specs(server_id: str = "") -> list[dict[str, Any]]:
    """Build agent tool specs for cached MCP tools.

    Args:
        server_id: Optional filter for one server; empty covers all enabled.

    Returns:
        List of tool spec mappings compatible with ``lazy_agent.register_tools``.
    """
    specs: list[dict[str, Any]] = []
    for tool in cached_tools(server_id):
        sid = str(tool.get("server", ""))
        name = str(tool.get("name", ""))
        schema = dict(tool.get("input_schema") or {})
        params = dict(schema.get("properties") or {})
        required = list(schema.get("required") or [])

        def _make(args: dict | None = None, _sid: str = sid, _name: str = name, **kwargs):
            merged = dict(args or {})
            merged.update(kwargs)
            try:
                result = call_tool(_sid, _name, merged)
                return result.get("text", "")
            except Exception as exc:
                return f"execution failed: MCP {_sid}/{_name}: {exc}"

        specs.append(
            {
                "name": f"mcp__{sid}__{name}",
                "description": str(tool.get("description", "") or f"MCP tool {name} on {sid}")[:1000],
                "func": _make,
                "parameters": params,
                "required": required,
            }
        )
    return specs


def stats() -> dict[str, Any]:
    """Return registry counts and cache health."""
    servers = list(_doc().get("servers", []))
    return {
        "servers": len(servers),
        "enabled": sum(1 for item in servers if item.get("enabled", True)),
        "tools": sum(len(item.get("tools", []) or []) for item in servers),
        "errors": sum(1 for item in servers if item.get("status") == "error"),
        "cache_fresh": sum(1 for item in servers if _cache_fresh(item)),
    }


__all__ = [
    "DEFAULT_CACHE_TTL_SEC",
    "DEFAULT_TIMEOUT_SEC",
    "MCPError",
    "TRANSPORTS",
    "agent_tool_specs",
    "cached_tools",
    "call_tool",
    "discover_all",
    "discover_server",
    "get_server",
    "list_servers",
    "normalize_server",
    "remove_server",
    "save_server",
    "set_enabled",
    "stats",
]
