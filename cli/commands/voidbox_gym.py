"""VoidBox gym CLI command set — Windows-sandbox behavioural triage.

VoidBox runs on a Windows host and drops its analysis exports into the
shared export directory; this command set turns them into gym CTF records
and surfaces the scoreboard. Definitions live in ``playbooks/gym_voidbox.yaml``.
"""

from __future__ import annotations

import cmd2

from cli.commands._base import LazyOwnCommandSet
from modules.voidbox_gym import catalogue, ingest, scoreboard, status
from utils import miscellaneous_category, print_error, print_msg, print_succ


class VoidBoxGymCommandSet(LazyOwnCommandSet):
    """VoidBox behavioural-analysis gym control plane."""

    phase = "lab"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_voidbox(self, line: str) -> None:
        """VoidBox gym control plane.

        Usage: voidbox status | voidbox ingest [run_id | --latest] |
        voidbox scoreboard | voidbox exports

        Args:
            line: Subcommand and arguments.
        """
        parts = line.strip().split()
        sub = parts[0].lower() if parts else "status"
        if sub == "status":
            row = status()
            print_msg(f"[voidbox] export_dir={row['export_dir']}")
            if row["ready"]:
                print_succ(f"[voidbox] ready — runs: {', '.join(row['runs'])}")
            else:
                print_error(
                    "[voidbox] not ready — run VoidBox headless on the Windows host "
                    "and point orchestrator.environment.GYM_INSTALL_PATH at the share"
                )
            return
        if sub == "exports":
            for row in catalogue():
                print_msg(
                    f"[voidbox] {row['name']} verdict={row['verdict']} "
                    f"score={row['score']} mitre={row['mitre_hits']} events={row['events']}"
                )
            return
        if sub == "ingest":
            args = parts[1:]
            if args and args[0] == "--latest":
                runs = [row["name"] for row in catalogue()]
                if not runs:
                    print_error("[voidbox] no exports available")
                    return
                run_id = runs[-1]
            elif args:
                run_id = args[0]
            else:
                print_error("[voidbox] usage: voidbox ingest <run_id | --latest>")
                return
            try:
                result = ingest(run_id)
            except FileNotFoundError as exc:
                print_error(f"[voidbox] {exc}")
                return
            print_succ(
                f"[voidbox] {result['run']} verdict={result['verdict']} "
                f"captured={result['captured']}/{len(result['records'])}"
            )
            return
        if sub == "scoreboard":
            board = scoreboard()
            print_msg(f"[voidbox] scoreboard captured={board['captured']}/{board['total']}")
            for run in board["runs"]:
                print_msg(f"[voidbox] {run['vuln_id']}: {run['status']}")
            return
        print_error("[voidbox] unknown subcommand: use status|ingest|scoreboard|exports")
