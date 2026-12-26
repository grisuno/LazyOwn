"""Campaign cron shell commands: persistent scheduled commands, chains and tasks.

The jobs live in the shared loop SQLite state database and are usable both
inside the autonomous loop (engine round stage) and outside it (daemon
ticker). Every action here delegates to :mod:`modules.campaign_cron`; no
scheduling logic lives in the shell command.
"""

from __future__ import annotations

import json
import shlex
import time

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg, print_warn


class CampaignCronCommandSet(LazyOwnCommandSet):
    """Administer persistent campaign cron jobs and the cron ticker."""

    phase = "misc"
    category = miscellaneous_category

    def _usage(self) -> None:
        """Print the lazy_cron usage table."""
        print_msg(
            "Usage: lazy_cron list [--json] | status | scheduler start|stop|status\n"
            "       lazy_cron add command <name> <schedule> <command...> [--misfire skip|run_once] [--disabled]\n"
            "       lazy_cron add chain <name> <schedule> <chain> [target] [--misfire ...] [--disabled]\n"
            "       lazy_cron add task <name> <schedule> <goal...> [--misfire ...] [--disabled]\n"
            "       lazy_cron remove|enable|disable|run <name> | runs [name] [--limit N]\n"
            "Schedule: HH:MM, every:<seconds> or a quoted 5-field crontab expression."
        )

    @staticmethod
    def _flag_value(tokens: list[str], flag: str, default: str = "") -> tuple[list[str], str]:
        """Extract ``--flag value`` from tokens, returning the rest and value."""
        rest: list[str] = []
        value = default
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token == flag and index + 1 < len(tokens):
                value = tokens[index + 1]
                index += 2
                continue
            if token.startswith(flag + "="):
                value = token.split("=", 1)[1]
                index += 1
                continue
            rest.append(token)
            index += 1
        return rest, value

    def _add(self, args: list[str]) -> None:
        """Handle ``lazy_cron add ...``."""
        from modules import campaign_cron

        if len(args) < 4:
            self._usage()
            return
        kind = args[0].strip().lower()
        name = args[1].strip()
        schedule = args[2].strip()
        rest = args[3:]
        rest, misfire = self._flag_value(rest, "--misfire", "skip")
        disabled = "--disabled" in rest
        rest = [token for token in rest if token != "--disabled"]
        if not rest:
            print_error("Missing command, chain or goal for the job")
            return
        if kind == "command":
            payload: dict = {"command": " ".join(rest)}
        elif kind == "chain":
            payload = {"chain": rest[0]}
            if len(rest) > 1:
                payload["target"] = rest[1]
        elif kind == "task":
            payload = {"goal": " ".join(rest)}
        else:
            print_error("Kind must be command, chain or task")
            return
        try:
            job = campaign_cron.add_job(
                name,
                schedule,
                kind=kind,
                payload=payload,
                enabled=not disabled,
                misfire=misfire,
                created_by="cli",
            )
        except ValueError as exc:
            print_error(f"Cron job rejected: {exc}")
            return
        print_msg(
            f"Cron job {job['name']} kind={job['kind']} schedule={job['schedule']} "
            f"enabled={job['enabled']} next_run={job['next_run']:.0f}"
        )

    @cmd2.with_category(miscellaneous_category)
    def do_lazy_cron(self, line):
        """Administer persistent campaign cron jobs (commands, chains, loop tasks).

        Jobs are stored in the shared loop SQLite database and fire from the
        autonomous loop round or the daemon cron ticker. Survive shell exits
        and can be created by operators, workers or the loop console.

        Usage:
            lazy_cron list [--json]
            lazy_cron status
            lazy_cron scheduler start|stop|status
            lazy_cron add command <name> <schedule> <command...>
            lazy_cron add chain <name> <schedule> <chain> [target]
            lazy_cron add task <name> <schedule> <goal...>
            lazy_cron remove|enable|disable|run <name>
            lazy_cron runs [name] [--limit N]

        Schedule formats: HH:MM, every:<seconds>, 5-field crontab.
        """
        from modules import campaign_cron

        args = shlex.split(line.strip()) if line.strip() else []
        if not args:
            self._usage()
            return
        action = args[0].lower()
        rest = args[1:]
        if action == "list":
            jobs = campaign_cron.list_jobs()
            if "--json" in rest:
                print_msg(json.dumps(jobs, indent=2, default=str))
                return
            if not jobs:
                print_msg("No campaign cron jobs scheduled.")
                return
            for job in jobs:
                state = "on" if job["enabled"] else "off"
                print_msg(
                    f"[{job['id']}] {job['name']} kind={job['kind']} schedule={job['schedule']} "
                    f"{state} next={job['next_run']:.0f} last_status={job['last_status']}"
                )
            return
        if action == "status":
            print_msg(json.dumps(campaign_cron.scheduler_status(), indent=2, default=str))
            return
        if action == "scheduler":
            sub = rest[0].lower() if rest else "status"
            if sub == "start":
                print_msg(json.dumps(campaign_cron.start_scheduler(), indent=2, default=str))
            elif sub == "stop":
                campaign_cron.stop_scheduler()
                print_msg("Campaign cron scheduler stopped.")
            else:
                print_msg(json.dumps(campaign_cron.scheduler_status(), indent=2, default=str))
            return
        if action == "add":
            self._add(rest)
            return
        if action in ("remove", "enable", "disable", "run"):
            if not rest:
                print_error(f"{action} requires a job name")
                return
            name = rest[0]
            if action == "remove":
                removed = campaign_cron.remove_job(name)
                print_msg(f"Removed {name}." if removed else f"Unknown cron job: {name}")
            elif action == "enable":
                changed = campaign_cron.set_enabled(name, True)
                print_msg(f"Enabled {name}." if changed else f"No change for {name}.")
            elif action == "disable":
                changed = campaign_cron.set_enabled(name, False)
                print_msg(f"Disabled {name}." if changed else f"No change for {name}.")
            else:
                started = time.monotonic()
                result = campaign_cron.run_job(name)
                if not result.get("ok") and result.get("error"):
                    print_error(str(result["error"]))
                else:
                    print_msg(
                        f"Ran {result.get('name', name)} status={result.get('status', '')} "
                        f"in {result.get('duration_ms', 0)}ms: {result.get('detail', '')}"
                    )
                del started
            return
        if action == "runs":
            rest, limit_text = self._flag_value(rest, "--limit", "20")
            try:
                limit = max(1, min(500, int(limit_text)))
            except ValueError:
                limit = 20
            name = rest[0] if rest else ""
            rows = campaign_cron.recent_runs(name=name, limit=limit)
            if not rows:
                print_msg("No cron runs recorded.")
                return
            for row in rows:
                print_msg(
                    f"{row['id']} {row['ts']:.0f} {row['name']} status={row['status']} "
                    f"{row['duration_ms']}ms {row['detail'][:120]}"
                )
            return
        if action == "help":
            self._usage()
            return
        print_warn(f"Unknown lazy_cron action: {action}")
        self._usage()


__all__ = ["CampaignCronCommandSet"]
