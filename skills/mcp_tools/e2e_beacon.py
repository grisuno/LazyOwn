"""MCP tool ``lazyown_e2e_beacon``: verify beacon delivery end to end."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp import types

from mcp_tools._context import MCPContext

TOOL = types.Tool(
    name="lazyown_e2e_beacon",
    description=(
        "Run the full Windows beacon delivery e2e and return every step's output: "
        "C2 credentials, encrypted SQLite key history, staged config, remote process, "
        "deploy, real check-in, command round-trip and final process evidence. "
        "Writes a JSON report under sessions/e2e/."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "Windows target IP (default 192.168.56.10).",
            },
            "wait_s": {
                "type": "number",
                "description": "Seconds to wait for a real beacon check-in (default 90).",
            },
            "replace": {
                "type": "boolean",
                "description": "Replace a running beacon (default true). Set false to only inspect.",
            },
        },
        "required": [],
    },
)


async def handle(arguments: dict[str, Any], tool_name: str, ctx: MCPContext) -> list:
    """Run the e2e verifier in a worker thread and return its JSON report."""
    from modules.e2e_beacon import DEFAULT_TARGET, DEFAULT_WAIT_S, run_e2e

    target = str(arguments.get("target") or DEFAULT_TARGET)
    wait_s = float(arguments.get("wait_s") or DEFAULT_WAIT_S)
    replace = bool(arguments.get("replace", True))
    result = await asyncio.get_event_loop().run_in_executor(
        None,
        lambda: run_e2e(target=target, wait_s=wait_s, replace=replace),
    )
    return ctx.text(tool_name, json.dumps(result, indent=2))
