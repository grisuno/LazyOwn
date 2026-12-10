"""MCP tool ``lazyown_capabilities``: discover addons by proven capabilities."""

from __future__ import annotations

import json
from typing import Any

from mcp import types
from mcp_tools._context import MCPContext

TOOL = types.Tool(
    name="lazyown_capabilities",
    description=(
        "Query the addon capability matrix: what each lazyaddon can actually do "
        "(permissions, target platforms, dependencies, produced evidence, scope "
        "restrictions), validated against its declared contract and tests. Use "
        "action=discover to select tools by capability instead of name."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["matrix", "discover", "show", "validate"],
                "description": "Matrix summary (default), discovery query, one proof, or validation.",
                "default": "matrix",
            },
            "permission": {"type": "string", "description": "Required permission token for discover."},
            "platform": {"type": "string", "description": "Required target platform for discover."},
            "evidence": {"type": "string", "description": "Required evidence kind for discover."},
            "scope": {"type": "string", "description": "Scope flag that must be true for discover."},
            "id": {"type": "string", "description": "Capability id for show."},
            "addon": {"type": "string", "description": "Addon name for show."},
        },
    },
)


def handle(arguments: dict[str, Any], tool_name: str, ctx: MCPContext) -> list:
    """Handle the lazyown_capabilities MCP tool."""
    from modules import capability_manifest

    action = str(arguments.get("action") or "matrix").strip().lower()
    if action == "validate":
        return ctx.text(tool_name, json.dumps(capability_manifest.validate(), indent=2))
    matrix = capability_manifest.build_matrix()
    if action == "discover":
        rows = capability_manifest.discover(
            matrix,
            permission=str(arguments.get("permission") or ""),
            platform=str(arguments.get("platform") or ""),
            evidence=str(arguments.get("evidence") or ""),
            scope=str(arguments.get("scope") or ""),
        )
        return ctx.text(tool_name, json.dumps({"count": len(rows), "capabilities": rows}, indent=2))
    if action == "show":
        wanted_id = str(arguments.get("id") or "")
        wanted_addon = str(arguments.get("addon") or "")
        rows = [
            entry
            for entry in matrix.get("capabilities", [])
            if (not wanted_id or entry.get("id") == wanted_id)
            and (not wanted_addon or entry.get("addon") == wanted_addon)
        ]
        return ctx.text(tool_name, json.dumps({"count": len(rows), "capabilities": rows}, indent=2))
    summary = {
        "schema": matrix.get("schema"),
        "addons_scanned": matrix.get("addons_scanned", 0),
        "declared": matrix.get("declared", 0),
        "missing": matrix.get("missing", []),
        "permissions": matrix.get("permissions", []),
        "evidence": matrix.get("evidence", []),
        "problems": matrix.get("problems", []),
    }
    return ctx.text(tool_name, json.dumps(summary, indent=2))
