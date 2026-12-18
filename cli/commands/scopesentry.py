"""ScopeSentry ASM sync commands.

The MCP client and the asset-graph import live in
:mod:`modules.scopesentry_sync`; this command set only parses the
operator line, resolves ``scopesentry_url`` / ``scopesentry_api_key``
from ``payload.json`` and prints a summary.
"""

from __future__ import annotations

import json
import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg

ACTIONS = ("tools", "sync", "call")


class ScopeSentryCommandSet(LazyOwnCommandSet):
    """Sync ScopeSentry ASM assets into the LazyOwn asset graph."""

    phase = "recon"
    category = miscellaneous_category

    def _config(self):
        """Resolve the ScopeSentry connection from the shell payload."""
        from modules.scopesentry_sync import sentry_config

        return sentry_config(self.params)

    @cmd2.with_category(miscellaneous_category)
    def do_scopesentry(self, line: str) -> None:
        """ScopeSentry attack-surface-management sync.

        Usage:
            scopesentry tools
            scopesentry sync [tool] [key=value ...]
            scopesentry call <tool> [json-arguments]

        The endpoint and API key come from ``scopesentry_url`` and
        ``scopesentry_api_key`` in payload.json. Assets are imported into
        the shared loop asset graph (scope gate applied).
        """
        from modules.lazy_loop import AssetGraph
        from modules.scopesentry_sync import ScopeSentryError, call_tool, list_tools, sync

        args = shlex.split(line) if line.strip() else []
        if not args or args[0] not in ACTIONS:
            print_error(f"Usage: scopesentry <{'|'.join(ACTIONS)}> ...")
            return
        try:
            config = self._config()
        except ScopeSentryError as exc:
            print_error(str(exc))
            return
        action, rest = args[0], args[1:]
        try:
            if action == "tools":
                tools = list_tools(config)
                for tool in tools:
                    print_msg(f"  {tool.get('name', '?')}: {str(tool.get('description', ''))[:100]}")
                print_msg(f"[*] {len(tools)} tool(s)")
                return
            if action == "sync":
                tool = rest[0] if rest else ""
                arguments: dict = {}
                for token in rest[1:]:
                    key, _, value = token.partition("=")
                    if key:
                        arguments[key] = value
                summary = sync(config, AssetGraph(), tool=tool, arguments=arguments)
                print_msg(f"[+] {json.dumps(summary, sort_keys=True)}")
                return
            if not rest:
                print_error("Usage: scopesentry call <tool> [json-arguments]")
                return
            payload = json.loads(" ".join(rest[1:])) if len(rest) > 1 else {}
            answer = call_tool(config, rest[0], payload)
            print_msg(json.dumps(answer, indent=1)[:4000] if not isinstance(answer, str) else answer[:4000])
        except (ScopeSentryError, ValueError) as exc:
            print_error(str(exc))


__all__ = ["ScopeSentryCommandSet"]
