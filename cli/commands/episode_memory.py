"""Cross-campaign episode memory shell commands."""

from __future__ import annotations

import json
import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg, print_succ


class LazyEpisodeCommandSet(LazyOwnCommandSet):
    """Inspect, capture and recall scenario-keyed campaign episode plans."""

    phase = "orchestration"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_lazy_episode(self, line):
        """Operate the cross-campaign episode-memory store.

        Usage:
            lazy_episode report [fingerprint]
            lazy_episode show <fingerprint>
            lazy_episode recall <task_id>
            lazy_episode record <task_id>
            lazy_episode clear [fingerprint]
        """
        from modules.loop import episode_memory

        args = shlex.split(line.strip()) if line.strip() else []
        action = args[0] if args else "report"
        positional = [item for item in args[1:] if not item.startswith("--")]
        if action == "report":
            print_msg(json.dumps(episode_memory.report(positional[0] if positional else ""), indent=2, sort_keys=True))
            return
        if action == "show":
            if not positional:
                print_error("show expects a scenario fingerprint")
                return
            print_msg(json.dumps(episode_memory.report(positional[0]), indent=2, sort_keys=True))
            return
        if action == "recall":
            if not positional:
                print_error("recall expects a task_id")
                return
            rows = episode_memory.recall(positional[0])
            if not rows:
                print_msg("no verified episode plans recalled for that task")
                return
            print_msg(episode_memory.render_episodes(rows))
            return
        if action == "record":
            if not positional:
                print_error("record expects a task_id")
                return
            row = episode_memory.record_task(positional[0])
            if row is None:
                print_error("failed to record episode (disabled or unknown task)")
                return
            print_succ(
                f"episode recorded: fingerprint={row.get('fingerprint')} verified={row.get('verified')} "
                f"steps={len(row.get('steps') or [])}"
            )
            return
        if action == "clear":
            fingerprint = positional[0] if positional else ""
            if episode_memory.clear(fingerprint):
                print_succ("episode memory cleared" + (f" for {fingerprint}" if fingerprint else ""))
            else:
                print_error("failed to clear episode memory")
            return
        print_error(f"unknown lazy_episode action: {action}")


def register(registry):
    """Register the command set with the CLI registry.

    Args:
        registry: CLI command registry.
    """
    registry.add(LazyEpisodeCommandSet)
