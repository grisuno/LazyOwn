"""apt_distil CommandSet: scenario experience, EDR feedback and gym epochs."""

from __future__ import annotations

import json
import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet, extract_flag
from utils import miscellaneous_category, print_error, print_msg, print_succ


class AptDistilCommandSet(LazyOwnCommandSet):
    """Inspect and feed the scenario-conditioned campaign experience ledger."""

    phase = "research"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_apt_distil(self, line):
        """Scenario experience ledger: ingest|stats|block|edr|epochs|clear.

        Usage:
            apt_distil ingest <task> [--json]
            apt_distil stats [scenario_key] [--task T] [--json]
            apt_distil block [--task T]
            apt_distil scan <format> <path> [--target HOST] [--task T --apply] [--json]
            apt_distil edr <task> <profile> <activity> [--detected] [--text TEXT]
            apt_distil epochs <gym_id> [--n N] [--target IP] [--rounds N] [--dry-run]
            apt_distil clear -y

        Args:
            line: Action and arguments.
        """
        try:
            args = shlex.split(line or "")
        except ValueError as exc:
            print_error(f"apt_distil: {exc}")
            return
        if not args:
            print_error("Usage: apt_distil ingest|stats|block|edr|epochs|clear ...")
            return
        action = args[0].lower()
        if action == "ingest":
            self._ingest(args)
        elif action == "stats":
            self._stats(args)
        elif action == "block":
            self._block(args)
        elif action == "scan":
            self._scan(args)
        elif action == "edr":
            self._edr(args)
        elif action == "epochs":
            self._epochs(args)
        elif action == "clear":
            self._clear(args)
        else:
            print_error(f"Unknown apt_distil action: {action}")

    def _task_id(self, args: list[str]) -> str:
        task = extract_flag(args, "--task") or ""
        rest = [arg for arg in args[1:] if not arg.startswith("--")]
        if not task and rest and not rest[0].startswith(("--",)):
            candidate = rest[0]
            if candidate.startswith("t") and candidate[1:].isdigit():
                task = candidate
        return task

    def _ingest(self, args: list[str]) -> None:
        from modules.apt_distil import ingest_task

        rest = [arg for arg in args[1:] if not arg.startswith("--")]
        if not rest:
            print_error("Usage: apt_distil ingest <task> [--json]")
            return
        result = ingest_task(rest[0])
        if "--json" in args:
            print_msg(json.dumps(result, indent=2, default=str)[:12000])
            return
        print_succ(
            f"apt_distil: {result['task_id']} scenario={result['scenario_key']} "
            f"stored={result['stored']}/{result['candidates']}"
        )

    def _stats(self, args: list[str]) -> None:
        from modules.apt_distil import summary

        task = extract_flag(args, "--task") or ""
        rest = [arg for arg in args[1:] if not arg.startswith("--") and arg != task]
        scenario = rest[0] if rest else ""
        payload = summary(task_id=task, scenario_key=scenario)
        if "--json" in args:
            print_msg(json.dumps(payload, indent=2, default=str)[:12000])
            return
        print_msg(
            f"scenario={payload.get('scenario_key') or 'all'} attempts={payload.get('attempts', 0)} "
            f"success_rate={payload.get('success_rate', 0.0)} detection_rate={payload.get('detection_rate', 0.0)}"
        )
        for row in payload.get("ranked", [])[:10]:
            print_msg(
                f"  {row.get('action_kind')}:{row.get('action_id')} {row.get('successes')}/{row.get('attempts')} "
                f"score={row.get('score')} det={row.get('detection_rate')}"
            )

    def _block(self, args: list[str]) -> None:
        from modules.apt_distil import worker_block

        task = self._task_id(args)
        if not task:
            print_error("Usage: apt_distil block --task T")
            return
        text = worker_block(task)
        print_msg(text or "[*] no apt_distil experience for this scenario yet.")

    def _scan(self, args: list[str]) -> None:
        from modules.loop import scan_ingest

        task = extract_flag(args, "--task") or ""
        target = extract_flag(args, "--target") or ""
        rest = [arg for arg in args[1:] if not arg.startswith("--") and arg not in {task, target}]
        if len(rest) < 2:
            print_error("Usage: apt_distil scan <format> <path> [--target HOST] [--task T --apply] [--json]")
            return
        fmt, path = rest[0], rest[1]
        try:
            parsed = scan_ingest.parse_file(path, format_name=fmt, target=target)
        except (OSError, ValueError) as exc:
            print_error(f"scan ingest failed: {exc}")
            return
        applied = {}
        if "--apply" in args:
            if not task:
                print_error("--apply requires --task T")
                return
            applied = scan_ingest.apply_to_task(task, parsed)
        payload = {
            "format": parsed.get("format"),
            "assets": len(parsed.get("assets", [])),
            "facts": len(parsed.get("facts", [])),
            "findings": len(parsed.get("findings", [])),
            "applied": applied,
        }
        if "--json" in args:
            print_msg(json.dumps({**payload, "parsed": parsed}, indent=2, default=str)[:12000])
            return
        print_succ(
            f"scan {payload['format']}: assets={payload['assets']} facts={payload['facts']} "
            f"findings={payload['findings']}" + (f" applied={applied}" if applied else "")
        )

    def _edr(self, args: list[str]) -> None:
        from modules.apt_distil import record_edr_observation

        task = extract_flag(args, "--task") or ""
        rest = [arg for arg in args[1:] if not arg.startswith("--") and arg != task]
        if not task and rest:
            task = rest.pop(0)
        if not rest:
            print_error("Usage: apt_distil edr <task> <profile> <activity> [--detected] [--text TEXT]")
            return
        profile = rest.pop(0)
        activity = " ".join(rest) or "unknown"
        recorded = record_edr_observation(
            task,
            activity=activity,
            detected="--detected" in args,
            alert_text=extract_flag(args, "--text") or "",
            edr_profile=profile,
        )
        print_msg("[+] detection observation stored." if recorded else "[*] duplicate or invalid observation.")

    def _epochs(self, args: list[str]) -> None:
        from modules.apt_distil.epochs import render_summary, run_gym_epochs

        rest = [arg for arg in args[1:] if not arg.startswith("--")]
        if not rest:
            print_error("Usage: apt_distil epochs <gym_id> [--n N] [--target IP] [--rounds N] [--dry-run]")
            return
        gym_id = rest[0]
        raw_n = extract_flag(args, "--n") or "3"
        raw_rounds = extract_flag(args, "--rounds") or "0"
        try:
            count = max(1, min(50, int(raw_n)))
            rounds = max(0, int(raw_rounds))
        except ValueError:
            print_error("--n and --rounds expect integers")
            return
        shell = self._resolve_shell()
        report = run_gym_epochs(
            gym_id,
            count=count,
            target=extract_flag(args, "--target") or "",
            shell=shell,  # nosec B604 - LazyOwn shell object, not subprocess
            rounds=rounds,
            dry_run="--dry-run" in args,
            edr_profile=extract_flag(args, "--edr") or "",
        )
        if report.get("error"):
            print_error(str(report["error"]))
            return
        print_msg(render_summary(report))

    def _clear(self, args: list[str]) -> None:
        from modules.apt_distil import clear

        if "-y" not in args and "--yes" not in args:
            print_error("apt_distil clear requires -y")
            return
        removed = clear()
        print_succ(f"cleared {removed} experience attempt(s)")


__all__ = ["AptDistilCommandSet"]
