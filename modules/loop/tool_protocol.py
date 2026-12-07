"""Generic JSON tool protocol for completion-only model backends.

Native function calling is not available on every backend (a llama.cpp
server can advertise only ``completion``). This module lets the loop still
drive real tools: the model replies with one JSON tool call per turn, the
loop executes it, appends the real result to the history and asks again.

It is the shared transport for the agentic planner and the agentic worker;
the tool implementations stay in their owning classes. The parser is
deliberately tolerant of fenced output and flat argument objects, but it
never turns a JSON fragment into a tool call.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable

_TOOL_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{1,40}$", re.IGNORECASE)
_INSPECT_TOOLS = frozenset(
    {
        "graph_overview",
        "get_situation",
        "read_situation",
        "list_facts",
        "list_findings",
        "list_assets",
        "list_untested_assets",
        "list_goals",
        "coverage",
        "node_detail",
        "list_worker_traces",
        "get_worker_trace",
        "search_all_worker_traces",
        "get_worker_output",
    }
)
_JSON_KEY_RE = re.compile(r'^\s*["\']?(?:command|cmd|reason|tool|action|arguments?|args)["\']?\s*:', re.IGNORECASE)


def _strip_fence(text: str) -> str:
    body = str(text or "").strip()
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z0-9]*\n?", "", body)
        body = re.sub(r"\n?```$", "", body).strip()
    return body


def _json_objects(text: str) -> list[dict]:
    """Return every balanced JSON object found in a reply.

    Args:
        text: Raw reply.

    Returns:
        Parsed dictionaries in encounter order; invalid fragments are skipped.
    """
    out: list[dict] = []
    body = str(text or "")
    index = 0
    length = len(body)
    while index < length:
        if body[index] != "{":
            index += 1
            continue
        depth = 0
        in_string = False
        escaped = False
        end = index
        while end < length:
            char = body[end]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(body[index : end + 1])
                    except ValueError:
                        value = None
                    if isinstance(value, dict):
                        out.append(value)
                    index = end
                    break
            end += 1
        index += 1
    return out


def _call_from_dict(data: dict, allowed: set[str]) -> dict | None:
    """Build a tool call from one parsed object or return ``None``."""
    nested = data.get("tool_call")
    if isinstance(nested, dict):
        data = {**data, **nested}
    name = str(data.get("tool") or data.get("action") or data.get("name") or "").strip()
    args = data.get("args")
    if not isinstance(args, dict):
        args = data.get("arguments")
    if not isinstance(args, dict):
        args = data.get("input")
    if not isinstance(args, dict):
        args = {
            key: value
            for key, value in data.items()
            if key not in ("tool", "action", "name", "args", "arguments", "input", "tool_call")
        }
    if not name and isinstance(data.get("command"), str):
        name = "run_command"
        args = {"command": data["command"]}
    if not name or not _TOOL_NAME_RE.match(name):
        return None
    if allowed and name.lower() not in allowed:
        return None
    return {"tool": name, "args": args}


def parse_tool_call(reply: str, allowed: Iterable[str] | None = None) -> dict | None:
    """Parse one JSON tool call from a model reply.

    Accepted shapes include a bare object, a fenced block, a markdown
    ``Tool Call: name`` line, and an object nested under ``tool_call``.
    The parser scans every balanced object, so prose around the JSON does
    not hide the call.

    Args:
        reply: Raw model reply.
        allowed: Optional tool-name allowlist (case-insensitive).

    Returns:
        ``{"tool": name, "args": {...}}`` or ``None`` when the reply is
        not a usable tool call.
    """
    text = _strip_fence(reply)
    if not text:
        return None
    wanted = {str(item).lower() for item in (allowed or [])}
    candidates: list[dict] = []
    try:
        direct = json.loads(text)
        if isinstance(direct, dict):
            candidates.append(direct)
    except ValueError:
        pass
    for block in re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL):
        try:
            value = json.loads(block)
        except ValueError:
            continue
        if isinstance(value, dict):
            candidates.append(value)
    candidates.extend(_json_objects(text))
    for data in candidates:
        call = _call_from_dict(data, wanted)
        if call is not None:
            return call
    xml_match = re.search(
        r"<function\s*[=:]\s*[\"']?([a-z_][a-z0-9_]{1,40})",
        text,
        re.IGNORECASE,
    )
    if xml_match and (not wanted or xml_match.group(1).lower() in wanted):
        args: dict = {}
        for item in candidates:
            for key in ("args", "arguments", "input"):
                if isinstance(item.get(key), dict):
                    args = dict(item[key])
                    break
            if args:
                break
        return {"tool": xml_match.group(1), "args": args}
    match = re.search(
        r"tool\s*(?:call|_call)\s*[:\-]?\s*[`*_\"']*\s*([a-z_][a-z0-9_]{1,40})",
        text,
        re.IGNORECASE,
    )
    if match and (not wanted or match.group(1).lower() in wanted):
        args: dict = {}
        for item in candidates:
            for key in ("args", "arguments", "input"):
                if isinstance(item.get(key), dict):
                    args = dict(item[key])
                    break
            if args:
                break
        if not args:
            for item in candidates:
                extra = {
                    key: value
                    for key, value in item.items()
                    if key not in ("tool", "action", "name", "args", "arguments", "input", "tool_call")
                }
                if extra:
                    args = extra
                    break
        return {"tool": match.group(1), "args": args}
    return None


def run_tool_loop(
    *,
    pool,
    members: list[dict],
    system_prompt: str,
    user_prompt: str,
    tools: dict[str, Callable[..., object]],
    max_turns: int = 4,
    max_tokens: int = 700,
    task_id: str = "",
    finish_tools: Iterable[str] = ("finish", "finish_plan", "done"),
    on_event: Callable[[str, str], None] | None = None,
) -> dict:
    """Drive a completion model through a bounded JSON tool loop.

    Args:
        pool: ``LlmPool``-compatible object with ``complete``.
        members: Ordered backend members to use.
        system_prompt: Invariant role/tool contract.
        user_prompt: Task/situation for this run.
        tools: ``{name: callable(**args)}`` implementations.
        max_turns: Hard bound on model turns.
        max_tokens: Completion cap per turn.
        task_id: Task id for usage accounting and activity.
        finish_tools: Tool names that end the loop.
        on_event: Optional ``(kind, text)`` observer.

    Returns:
        Dict with ``turns``, ``tool_calls`` (list of names), ``finished``
        and the final ``history`` list.
    """
    history: list[str] = []
    calls: list[str] = []
    finished = False
    seen: dict[str, int] = {}
    finish = {str(name).lower() for name in finish_tools}
    for turn in range(1, max(1, int(max_turns)) + 1):
        prompt = (
            f"{system_prompt}\n\n"
            f"{user_prompt}\n\n"
            "History of your tool calls and their real results:\n"
            + ("\n\n".join(history[-8:]) if history else "(none yet)")
            + f"\n\nTurn {turn}/{max_turns}. Reply with exactly one JSON tool call."
        )
        try:
            reply = pool.complete(
                prompt,
                max_tokens=max_tokens,
                members=members or None,
                task_id=task_id,
                honor_routing=False,
            )
        except Exception as exc:
            if on_event:
                on_event("model-error", str(exc)[:200])
            break
        action = parse_tool_call(reply or "", allowed=tools.keys() | finish)
        if action is None:
            if on_event:
                on_event("unparseable", str(reply or "")[:300])
            if not any("unparseable reply" in item for item in history):
                history.append(
                    "SYSTEM: the previous reply was not a tool call. Reply with exactly one JSON "
                    'object such as {"tool": "graph_overview", "args": {}} and no prose.'
                )
                continue
            break
        name = action["tool"]
        args = dict(action.get("args") or {})
        calls.append(name)
        if name.lower() in finish:
            finished = True
            break
        signature = json.dumps([name.lower(), args], sort_keys=True, default=str)[:500]
        seen[signature] = seen.get(signature, 0) + 1
        if seen[signature] > 1:
            if on_event:
                on_event("repeated", f"{name} called with identical args {seen[signature]} times; stopping")
            break
        if seen[signature] == 2:
            history.append(
                f"SYSTEM: you already called {name} with identical args. Do not repeat it. "
                "Use the result above and reply with add_intent, prove_goal or finish_plan."
            )
            continue
        func = tools.get(name) or next((fn for key, fn in tools.items() if key.lower() == name.lower()), None)
        if func is None:
            history.append(f"TOOL {name}: unknown tool")
            continue
        try:
            result = func(**args)
        except TypeError as exc:
            result = f"argument error: {exc}"
        except Exception as exc:
            result = f"tool error: {exc}"
        text = str(result if result is not None else "")
        history.append(f"TOOL {name} {json.dumps(args, default=str)[:400]}\nRESULT: {text[:1600]}")
        if name.lower() in _INSPECT_TOOLS and turn < max_turns:
            history.append(
                "SYSTEM: inspection result recorded above. Do not inspect the same thing again; "
                "now reply with add_intent (ready direction), prove_goal (proven goal) or finish_plan."
            )
        if on_event:
            on_event("tool", f"{name}: {text[:300]}")
    return {"turns": len(calls), "tool_calls": calls, "finished": finished, "history": history}


__all__ = ["parse_tool_call", "run_tool_loop"]
