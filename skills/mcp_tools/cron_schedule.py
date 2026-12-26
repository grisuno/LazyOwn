"""MCP tool ``lazyown_cron_schedule`` (migrated from the call_tool dispatch chain)."""

from __future__ import annotations

from typing import Any

from mcp import types
from mcp_tools._context import MCPContext

TOOL = types.Tool(
    name="lazyown_cron_schedule",
    description=(
        "Schedule a persistent LazyOwn command using the built-in campaign "
        "cron store (SQLite, fires from the loop or the daemon ticker). LazyOwn's cron acts as a time-motor for autonomous activities: "
        "schedule recon at intervals, privesc attempts, lateral movement, or any "
        "command from the bridge catalog. Format: HH:MM. "
        "List scheduled crons or remove one by ID."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["add", "list", "remove"],
                "description": "'add' schedules a command; 'list' shows all; 'remove' deletes by ID.",
                "default": "list",
            },
            "time": {
                "type": "string",
                "description": "Execution time as HH:MM (required for action='add').",
                "default": "",
            },
            "command": {
                "type": "string",
                "description": "LazyOwn command to schedule (required for action='add').",
                "default": "",
            },
            "args": {
                "type": "string",
                "description": "Optional arguments for the command.",
                "default": "",
            },
            "cron_id": {
                "type": "string",
                "description": "Cron entry ID to remove (required for action='remove').",
                "default": "",
            },
        },
        "required": [],
    },
)


def handle(arguments: dict[str, Any], tool_name: str, ctx: MCPContext) -> list:
    """Handle the lazyown_cron_schedule MCP tool.

    Delegates to the persistent campaign cron store (SQLite), so jobs
    survive restarts and fire from the autonomous loop or the daemon
    ticker. Legacy ``scheduled.json`` entries are imported once by the
    store itself.
    """
    action = arguments.get("action", "list")
    from modules import campaign_cron

    if action == "list":
        jobs = campaign_cron.list_jobs()
        if not jobs:
            return ctx.text(
                tool_name,
                "No cron entries scheduled. Use action='add' time='HH:MM' command='...' "
                "to schedule a command. LazyOwn cron: cron HH:MM <command> [args]",
            )
        lines = [f"Scheduled crons ({len(jobs)}):"]
        for job in jobs:
            payload = job.get("payload") or {}
            command = str(payload.get("command", "") or payload.get("chain", "") or payload.get("goal", ""))
            state = "on" if job.get("enabled") else "off"
            lines.append(
                f"  [{job['name']}] {job['schedule']} ({job['kind']}, {state}) -> {command[:200]}"
            )
        return ctx.text(tool_name, "\n".join(lines))

    if action == "add":
        cron_time = str(arguments.get("time", "") or "").strip()
        command = str(arguments.get("command", "") or "").strip()
        if not cron_time or not command:
            return ctx.text(tool_name, "[cron_schedule] 'time' and 'command' are required.")
        cron_args = str(arguments.get("args", "") or "").strip()
        full_command = f"{command} {cron_args}".strip()
        import uuid as _uuid

        job_name = f"mcp-{str(_uuid.uuid4())[:8]}"
        try:
            job = campaign_cron.add_job(
                job_name,
                cron_time,
                kind="command",
                payload={"command": full_command},
                created_by="mcp",
            )
        except ValueError as exc:
            return ctx.text(tool_name, f"[cron_schedule] rejected: {exc}")
        return ctx.text(
            tool_name,
            f"Cron #{job['name']} added: {job['schedule']} -> {full_command}\n"
            "Stored in the persistent campaign cron SQLite table.",
        )

    if action == "remove":
        cron_id = str(arguments.get("cron_id", "") or "").strip()
        if not cron_id:
            return ctx.text(tool_name, "[cron_schedule] 'cron_id' is required for action='remove'.")
        if campaign_cron.remove_job(cron_id):
            return ctx.text(tool_name, f"Cron #{cron_id} removed.")
        return ctx.text(tool_name, f"Cron ID '{cron_id}' not found.")
    return ctx.text(tool_name, f"[cron_schedule] Unknown action '{action}'. Use: add, list, remove.")
