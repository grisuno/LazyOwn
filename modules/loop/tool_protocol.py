"""Generic JSON tool protocol for completion-only model backends.

Native function calling is not available on every backend (a llama.cpp
server can advertise only ``completion``). This module lets the loop still
drive real tools: the model replies with one JSON tool call per turn, the
loop executes it, appends the real result to the history and asks again.

The parser and the execution boundary live once in
:mod:`modules.tool_runtime`; this module is only the text transport and
the loop's history policy. The tool implementations stay in their owning
classes.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable

from modules.tool_runtime import (
    ModelCapabilities,
    ToolRegistry,
    model_tools,
    parse_text_call,
)

parse_tool_call = parse_text_call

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
_RESULT_CHARS = 1600
_CALL_CHARS = 400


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
    deadline: float = 0.0,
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
        deadline: Optional absolute epoch deadline; checked before every turn.

    Returns:
        Dict with ``turns``, ``tool_calls`` (list of names), ``finished``
        and the final ``history`` list.
    """
    registry = ToolRegistry.from_mapping(tools)
    snapshot = registry.snapshot(policy=model_tools(ModelCapabilities(native_tools=False), available=registry.names()))
    history: list[str] = []
    calls: list[str] = []
    finished = False
    seen: dict[str, int] = {}
    finish = {str(name).lower() for name in finish_tools}
    for turn in range(1, max(1, int(max_turns)) + 1):
        if deadline and time.time() >= deadline:
            if on_event:
                on_event("deadline", "tool loop stopped: task/run deadline reached")
            break
        try:
            from modules.loop import loop_prompts

            prompt = loop_prompts.effective(
                "tool_protocol_turn",
                {
                    "SystemPrompt": system_prompt,
                    "UserPrompt": user_prompt,
                    "History": "\n\n".join(history[-8:]) if history else "(none yet)",
                    "Turn": turn,
                    "MaxTurns": max_turns,
                },
            )
        except Exception:
            prompt = (
                f"{system_prompt}\n\n"
                f"{user_prompt}\n\n"
                "History of your tool calls and their real results:\n"
                + ("\n\n".join(history[-8:]) if history else "(none yet)")
                + f"\n\nTurn {turn}/{max_turns}. Reply with exactly one JSON tool call."
            )
        try:
            from modules.loop import context_telemetry as _ctx

            _ctx.record(
                task_id=task_id,
                lane="tool_loop",
                system_static=system_prompt,
                tools=sorted(tools),
                prompt=prompt,
            )
        except Exception:
            pass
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
        call = snapshot.parse(reply or "", extra_allowed=finish)
        if call is None:
            if on_event:
                on_event("unparseable", str(reply or "")[:300])
            if not any("unparseable reply" in item for item in history):
                try:
                    from modules.loop import loop_prompts

                    reminder = loop_prompts.effective("tool_protocol_unparseable")
                except Exception:
                    reminder = (
                        "SYSTEM: the previous reply was not a tool call. Reply with exactly one JSON "
                        'object such as {"tool": "graph_overview", "args": {}} and no prose.'
                    )
                history.append(reminder)
                continue
            break
        name = call.name
        args = dict(call.arguments)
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
        outcome = snapshot.execute(call)
        text = outcome.content
        history.append(f"TOOL {name} {json.dumps(args, default=str)[:_CALL_CHARS]}\nRESULT: {text[:_RESULT_CHARS]}")
        if name.lower() in _INSPECT_TOOLS and turn < max_turns:
            history.append(
                "SYSTEM: inspection result recorded above. Do not inspect the same thing again; "
                "now reply with add_intent (ready direction), prove_goal (proven goal) or finish_plan."
            )
        if on_event:
            on_event("tool", f"{name}: {text[:300]}")
    return {
        "turns": len(calls),
        "tool_calls": calls,
        "finished": finished,
        "history": history,
        "deadline": bool(deadline and time.time() >= deadline),
    }


__all__ = ["parse_tool_call", "run_tool_loop"]
