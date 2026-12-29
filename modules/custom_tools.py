"""Operator-defined custom tools exposed to the autonomous loop.

Kinds:
    command -- shell line with ``{arg}`` substituted and executed through
        the streaming runner (guard/scope/constraints still apply).
    script  -- ``.sh`` runs with bash, anything else with python3.
    http    -- URL/body templates with ``{arg}`` posting through the
        notification URL allowlist.

The planner proposes matches as ``custom tool <name> <target>`` intents
and the worker routes them to :func:`run_tool` in-process, so custom
tools get the same trigger+command contract as the rest of the loop.
"""

from __future__ import annotations

import json
import re
import shlex
import urllib.parse
import urllib.request
from pathlib import Path

KINDS = ("command", "script", "http", "shell")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,119}$")
MAX_HTTP_BODY = 200_000
DEFAULT_TIMEOUT_SEC = 60.0
STORE_NAME = "custom_tools.json"
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_SAFE_URL_RE = r"https?://[^\s\x00-\x1f\x7f]+"
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$")


def _store_file() -> Path:
    """Resolve the tool registry path through the lazy store layer."""
    from modules.lazy_loop import _store_path

    return _store_path(STORE_NAME)


def _load() -> dict:
    """Load the registry payload."""
    from core.atomic_store import load_json

    try:
        data = load_json(_store_file(), {"tools": []})
    except (OSError, ValueError):
        return {"tools": []}
    return data if isinstance(data, dict) else {"tools": []}


def _save(payload: dict) -> None:
    """Persist the registry payload."""
    from core.atomic_store import save_json

    path = _store_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    save_json(path, payload)


def validate_name(name: str) -> str:
    """Validate and return one custom tool name.

    Raises:
        ValueError: The name does not start lowercase or has invalid chars.
    """
    clean = str(name or "").strip()
    if not clean or not NAME_RE.match(clean):
        raise ValueError("custom tool name must start lowercase and use lowercase letters, digits, '_' or '-'")
    return clean


def add_tool(
    name: str,
    kind: str,
    target: str,
    description: str = "",
    method: str = "GET",
    body: str = "",
    timeout: float = DEFAULT_TIMEOUT_SEC,
    trigger: str = "",
    *,
    schema: dict | None = None,
    agents: list[str] | None = None,
    enabled: bool = True,
    deferred: bool = False,
    headers: dict | None = None,
    code: str = "",
) -> dict:
    """Register or replace one custom tool.

    Args:
        name: Tool name used in intents.
        kind: ``command``, ``script`` or ``http``.
        target: Command line, script path or URL template.
        description: Short text used for keyword matching.
        method: HTTP method for ``http`` tools.
        body: Request body template for ``http`` tools.
        timeout: Execution timeout in seconds.
        trigger: Comma/space separated service tokens (``http,https,smb``)
            that make the loop propose this tool when the matching
            service is discovered, exactly like ``tools/*.tool`` files.

    Returns:
        Stored tool entry.

    Raises:
        ValueError: Unknown kind or empty name/target.
    """
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    clean_name = validate_name(name)
    clean_target = (target or "").strip()
    if kind == "script" and code.strip() and not clean_target:
        clean_target = "inline"
    if not clean_target:
        raise ValueError("name and target are required")
    if kind == "http" and schema is not None and not isinstance(schema, dict):
        raise ValueError("schema must be a JSON object")
    payload = _load()
    tools = [tool for tool in payload.get("tools", []) if tool.get("name") != clean_name]
    entry = {
        "name": clean_name,
        "kind": kind,
        "target": clean_target[:2000],
        "description": (description or "")[:1000],
        "trigger": _trigger_tokens(trigger),
        "method": (method or "GET").upper()[:8] if kind == "http" else "",
        "body": (body or "")[:4000] if kind == "http" else "",
        "timeout": max(5.0, min(3600.0, float(timeout or DEFAULT_TIMEOUT_SEC))),
        "schema": dict(schema or {}),
        "agents": [str(agent)[:40] for agent in (agents or [])][:20],
        "enabled": bool(enabled),
        "deferred": bool(deferred),
        "headers": {str(k): str(v)[:2000] for k, v in dict(headers or {}).items()},
        "code": str(code or "")[:20000],
    }
    tools.append(entry)
    tools.sort(key=lambda tool: tool.get("name", ""))
    payload["tools"] = tools
    _save(payload)
    return dict(entry)


def update_tool(name: str, **fields) -> dict:
    """Update one existing custom tool, preserving unspecified fields."""
    existing = get_tool(str(name or "").strip())
    if existing is None:
        raise KeyError(f"unknown custom tool: {name}")
    merged = dict(existing)
    merged.update({key: value for key, value in fields.items() if value is not None})
    merged["name"] = existing.get("name", name)
    return add_tool(
        merged["name"],
        str(merged.get("kind", "command")),
        str(merged.get("target", "")),
        description=str(merged.get("description", "")),
        method=str(merged.get("method", "GET")),
        body=str(merged.get("body", "")),
        timeout=float(merged.get("timeout", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC),
        trigger=",".join(merged.get("trigger", []) or []),
        schema=merged.get("schema") or {},
        agents=merged.get("agents") or [],
        enabled=bool(merged.get("enabled", True)),
        deferred=bool(merged.get("deferred", False)),
        headers=merged.get("headers") or {},
        code=str(merged.get("code", "")),
    )


def remove_tool(name: str) -> bool:
    """Delete a tool by name."""
    payload = _load()
    tools = payload.get("tools", [])
    kept = [tool for tool in tools if tool.get("name") != name]
    if len(kept) == len(tools):
        return False
    payload["tools"] = kept
    _save(payload)
    return True


def list_tools() -> list[dict]:
    """Return every registered tool."""
    return list(_load().get("tools", []))


def get_tool(name: str) -> dict | None:
    """Find one tool by name."""
    for tool in list_tools():
        if tool.get("name") == name:
            return tool
    return None


def _trigger_tokens(raw: str) -> list[str]:
    """Normalize a comma/space separated trigger string into tokens."""
    return [token.strip().lower() for token in re.split(r"[,\s]+", raw or "") if token.strip()]


def match_tools(text: str, limit: int = 3) -> list[dict]:
    """Rank tools whose name/description/trigger keywords appear in the text."""
    lowered = (text or "").lower()
    if not lowered.strip():
        return []
    scored: list[tuple[int, dict]] = []
    for tool in list_tools():
        tokens = {
            token.lower()
            for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]+", f"{tool.get('name', '')} {tool.get('description', '')}")
            if len(token) >= 4
        }
        score = sum(1 for token in tokens if token in lowered)
        for trigger in tool.get("trigger", []) or []:
            if str(trigger).strip() and str(trigger).lower() in lowered:
                score += 3
        if tool.get("name", "").lower() in lowered:
            score += 2
        if score > 0:
            scored.append((score, tool))
    scored.sort(key=lambda pair: (-pair[0], pair[1].get("name", "")))
    return [tool for _score, tool in scored[: max(1, int(limit))]]


def run_custom_tool_line(command: str, on_output=None) -> str:
    """Dispatch a ``custom tool <name> <arg>`` command line to its tool.

    Single dispatcher shared by the loop runner executor and the worker
    execution fallback so the wire format is parsed in exactly one place.

    Args:
        command: Full ``custom tool <name> <arg>`` command line.
        on_output: Optional live line observer.

    Returns:
        Captured tool transcript or an ``execution failed:`` line.
    """
    parts = (command or "").split(maxsplit=4)
    name = parts[2] if len(parts) > 2 else ""
    arg = " ".join(parts[3:]).strip() if len(parts) > 3 else ""
    return str(run_tool(name, arg, on_output=on_output) or "")


def test_tool(spec: dict, arg: str = "", params: dict | None = None, on_output=None) -> dict:
    """Execute a possibly-unsaved custom tool spec and return output/error flag.

    Args:
        spec: Tool mapping with kind/target/body/headers/timeout/code.
        arg: Positional argument for ``{arg}`` placeholders.
        params: Optional named parameters for ``{name}`` placeholders.
        on_output: Optional live line observer.

    Returns:
        Dict with ``output`` and ``is_error``.
    """
    kind = str((spec or {}).get("kind", "command") or "").strip().lower()
    if kind not in ("command", "script", "http", "shell"):
        return {"output": f"unknown custom tool kind: {kind}", "is_error": True}
    if "\x00" in str(arg or ""):
        return {"output": "execution failed: null byte in argument rejected", "is_error": True}
    merged = dict(spec or {})
    merged.setdefault("target", "(inline)")
    if kind == "http":
        output = _run_http(merged, arg, on_output, params=params)
    elif kind == "script" and str(merged.get("code", "") or "").strip():
        output = _run_inline_script(merged, arg, params=params, on_output=on_output)
    else:
        text = _substitute(str(merged.get("target", "")), arg, params)
        if kind == "script":
            runner = "bash" if text.endswith(".sh") else "python3"
            text = f"{runner} {shlex.quote(text)} {shlex.quote(arg)}".strip()
        from modules.auto_registry import execute_streaming

        timeout = float(merged.get("timeout", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC)
        output = execute_streaming(text, on_output=on_output, timeout_sec=timeout)
    return {"output": str(output or ""), "is_error": str(output or "").startswith("execution failed:")}


def _substitute(template: str, arg: str, params: dict | None = None) -> str:
    """Substitute ``{arg}`` and named ``{param}`` placeholders safely."""
    text = str(template or "").replace("{arg}", shlex.quote(arg or ""))
    for key, value in dict(params or {}).items():
        rendered = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        text = text.replace("{" + str(key) + "}", shlex.quote(rendered))
    return text


def _run_inline_script(tool: dict, arg: str, params: dict | None = None, on_output=None) -> str:
    """Run inline script code from a temp file with parameter env/args."""
    import os
    import sys
    import tempfile

    code = str(tool.get("code", "") or "")
    target = str(tool.get("target", "") or "").lower()
    clean_arg = str(arg or "")
    if "\x00" in clean_arg:
        return "execution failed: null byte in argument rejected"
    suffix = ".sh" if target.endswith(".sh") or code.startswith("#!") and "bash" in code.splitlines()[0] else ".py"
    argv = ["bash"] if suffix == ".sh" else [sys.executable]
    timeout = max(1.0, min(3600.0, float(tool.get("timeout", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC)))
    handle = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8")
    try:
        handle.write(code)
        handle.close()
        from core.secret_env import scrubbed_environment

        env = scrubbed_environment(os.environ)
        env["TOOL_ARG"] = clean_arg
        try:
            env["TOOL_PARAMS"] = json.dumps(dict(params or {}), ensure_ascii=False)
        except Exception:
            env["TOOL_PARAMS"] = "{}"
        command = [*argv, handle.name]
        if suffix == ".sh":
            command.append(clean_arg)
        from core.safe_exec import safe_run_argv

        completed = safe_run_argv(command, timeout=timeout, extra_env=env, inherit_env=False)
        output = (completed.stdout or "") + ("\n" + completed.stderr if completed.stderr else "")
        if on_output is not None:
            for line in output.splitlines()[:200]:
                try:
                    on_output(line)
                except Exception:
                    pass
        return output.strip() or f"(exit {completed.returncode})"
    except Exception as exc:
        return f"execution failed: {exc}"
    finally:
        try:
            os.unlink(handle.name)
        except OSError:
            pass


def run_tool(name: str, arg: str = "", on_output=None) -> str:
    """Execute one custom tool and return its transcript.

    Args:
        name: Tool name.
        arg: Argument substituted into ``{arg}`` placeholders.
        on_output: Optional live line observer.

    Returns:
        Captured output or an ``execution failed:`` transcript line.
    """
    tool = get_tool(name)
    if tool is None:
        return f"execution failed: unknown custom tool: {name}"
    if not tool.get("enabled", True):
        return f"execution failed: custom tool disabled: {name}"
    if "\x00" in str(arg or ""):
        return "execution failed: null byte in argument rejected"
    kind = tool.get("kind", "")
    target = str(tool.get("target", ""))
    timeout = float(tool.get("timeout", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC)
    if kind == "http":
        return _run_http(tool, arg, on_output)
    if kind == "script" and str(tool.get("code", "") or "").strip():
        return _run_inline_script(tool, arg, on_output=on_output)
    line = target.replace("{arg}", shlex.quote(arg))
    if kind == "script":
        runner = "bash" if target.endswith(".sh") else "python3"
        line = f"{runner} {shlex.quote(target)} {shlex.quote(arg)}".strip()
    from modules.auto_registry import execute_streaming

    return execute_streaming(line, on_output=on_output, timeout_sec=timeout)


def _run_http(tool: dict, arg: str, on_output=None, params: dict | None = None) -> str:
    """Execute an http custom tool through the URL allowlist."""
    quoted = urllib.parse.quote(str(arg or ""), safe="")
    url = str(tool.get("target", "")).replace("{arg}", quoted)
    for key, value in dict(params or {}).items():
        url = url.replace("{" + str(key) + "}", urllib.parse.quote(str(value), safe=""))
    if not url.lower().startswith(("http://", "https://")):
        return "execution failed: http tool target must be a URL"
    if not re.fullmatch(_SAFE_URL_RE, url):
        return "execution failed: invalid URL"
    from modules.notify import url_allowed

    allowed, reason = url_allowed(url)
    if not allowed:
        return f"execution failed: url blocked ({reason})"
    method = str(tool.get("method") or "GET").upper()
    if method not in _HTTP_METHODS:
        return f"execution failed: unsupported http method: {method}"
    body = str(tool.get("body", "")).replace("{arg}", str(arg or ""))
    for key, value in dict(params or {}).items():
        rendered = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        body = body.replace("{" + str(key) + "}", rendered)
    data = body.encode() if body else None
    headers = {str(name): str(value) for name, value in dict(tool.get("headers") or {}).items()}
    for header_name, header_value in headers.items():
        if not _HEADER_NAME_RE.fullmatch(header_name) or any(
            char in header_value for char in ("\r", "\n", "\x00")
        ):
            return "execution failed: invalid http header"
    request = urllib.request.Request(url, data=data, method=method)
    for header_name, header_value in headers.items():
        request.add_header(header_name, header_value)
    if data and not any(name.lower() == "content-type" for name in headers):
        request.add_header("Content-Type", "application/json")
    timeout = max(1.0, min(3600.0, float(tool.get("timeout", 30) or DEFAULT_TIMEOUT_SEC)))

    class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN202
            joined = urllib.request.urljoin(req.full_url, newurl or "")
            if not re.fullmatch(_SAFE_URL_RE, joined):
                raise ValueError("redirect URL rejected")
            redirect_ok, why = url_allowed(joined)
            if not redirect_ok:
                raise ValueError(f"redirect blocked ({why})")
            return super().redirect_request(req, fp, code, msg, headers, joined)

    opener = urllib.request.build_opener(_GuardedRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = response.read(MAX_HTTP_BODY).decode("utf-8", "replace")
    except Exception as exc:
        return f"execution failed: {exc}"
    if on_output is not None:
        try:
            for line in payload.splitlines()[:200]:
                on_output(line)
        except Exception:
            pass
    return f"HTTP {method} {url} :: {payload[:4000]}"


__all__ = [
    "DEFAULT_TIMEOUT_SEC",
    "KINDS",
    "NAME_RE",
    "add_tool",
    "get_tool",
    "list_tools",
    "match_tools",
    "remove_tool",
    "run_tool",
    "test_tool",
    "update_tool",
    "validate_name",
]
