"""apt_campaign CommandSet: fan one goal out into ten parallel APT persona tasks."""

from __future__ import annotations

import json
import os
import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet, extract_flag
from modules import apt_campaign
from modules.loop.swarm import SWARM_ENV
from utils import (
    miscellaneous_category,
    print_error,
    print_msg,
    print_succ,
)


class AptCampaignCommandSet(LazyOwnCommandSet):
    """Run a multi-APT persona campaign against a shared range."""

    phase = "orchestration"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_apt_campaign(self, line):
        """Launch one loop task per APT persona in parallel on a shared range.

        Usage:
            apt_campaign [--target T] [--personas P1,P2,...] [--goal G]
                         [--rounds N] [--workers N] [--concurrency N]
                         [--swarm|--no-swarm] [--dry-run] [--json]

        Defaults: every registered persona, target from payload ``rhost``,
        a shared goal, concurrency 3. ``--swarm`` opts the whole run into
        swarm claims/leases and LLM backpressure. ``--dry-run`` prints the
        persona plan and the attribution manifest without executing.
        """
        try:
            args = shlex.split(line or "")
        except ValueError as exc:
            print_error(f"apt_campaign: {exc}")
            return
        params = dict(self.params or {})
        target = extract_flag(args, "--target") or str(params.get("rhost", "") or "")
        goal = extract_flag(args, "--goal") or "compromise the range and exfiltrate a proof artifact"
        raw_personas = extract_flag(args, "--personas") or ""
        rounds_raw = extract_flag(args, "--rounds") or "0"
        workers_raw = extract_flag(args, "--workers") or "0"
        concurrency_raw = extract_flag(args, "--concurrency") or "3"
        dry_run = "--dry-run" in args
        as_json = "--json" in args
        swarm = "--no-swarm" not in args

        if not target and not dry_run:
            print_error("apt_campaign: no target (use --target or set rhost in payload.json)")
            return

        persona_names = [p.strip() for p in raw_personas.split(",") if p.strip()] if raw_personas else None
        try:
            personas = apt_campaign.resolve_personas(persona_names)
        except ValueError as exc:
            print_error(f"apt_campaign: {exc}")
            return

        try:
            rounds = max(0, int(rounds_raw))
            workers = max(0, int(workers_raw))
            concurrency = max(1, int(concurrency_raw))
        except ValueError:
            print_error("apt_campaign: --rounds/--workers/--concurrency expect integers")
            return

        if dry_run:
            self._report_dry_run(personas, goal, target, rounds, workers, concurrency, as_json, swarm)
            return

        from modules.lazy_engine import LazyEngine

        engine = LazyEngine()
        try:
            entries = apt_campaign.create_persona_tasks(goal, target, personas, engine=engine)
        except Exception as exc:
            print_error(f"apt_campaign: task creation failed ({exc})")
            return

        if swarm:
            os.environ[SWARM_ENV] = "1"
            print_msg("[*] swarm mode enabled for this campaign (claims/leases + LLM backpressure)")

        print_msg(f"[*] campaign: {len(entries)} persona task(s), target={target}, goal='{goal}'")
        summary = apt_campaign.run_campaign(
            self._resolve_shell(),
            params,
            entries,
            goal,
            target,
            rounds=rounds,
            workers=workers,
            concurrency=concurrency,
            swarm=swarm,
        )
        self._report_summary(summary, as_json)

    def _report_dry_run(self, personas, goal, target, rounds, workers, concurrency, as_json, swarm) -> None:
        """Print the campaign plan without executing."""
        rows = [
            {
                "persona": p.get("persona"),
                "playbook": p.get("playbook"),
                "noise_tier": p.get("noise_tier"),
                "platforms": list(p.get("platforms", ()) or ()),
            }
            for p in personas
        ]
        payload = {
            "mode": "dry-run",
            "goal": goal,
            "target": target,
            "rounds": rounds,
            "workers": workers,
            "concurrency": concurrency,
            "swarm": swarm,
            "personas": rows,
        }
        if as_json:
            print_msg(json.dumps(payload, indent=2, default=str)[:12000])
            return
        print_msg(f"[*] dry-run: {len(rows)} persona task(s) would launch")
        print_msg(f"    swarm={swarm} concurrency={concurrency} rounds={rounds} workers={workers}")
        for row in rows:
            print_msg(
                f"    {row['persona']:<14} playbook={row['playbook']:<16} "
                f"noise={row['noise_tier']:<10} platforms={','.join(row['platforms'])}"
            )

    def _report_summary(self, summary, as_json) -> None:
        """Print the campaign run summary."""
        if as_json:
            print_msg(json.dumps(summary, indent=2, default=str)[:16000])
            return
        print_succ(
            f"apt_campaign {summary.get('campaign_id')}: {summary.get('ok')}/{summary.get('personas')} "
            f"persona tasks completed (failed={summary.get('failed')}, swarm={summary.get('swarm')})"
        )
        results = summary.get("results") or {}
        for persona, result in results.items():
            status = "error" if result.get("error") else result.get("status", "?")
            print_msg(f"    {persona:<14} task={result.get('task_id', '?'):<8} status={status}")
        manifest = summary.get("manifest")
        if manifest:
            print_msg(f"    attribution manifest: {manifest}")
        feedback = summary.get("feedback") or {}
        if feedback.get("artifact"):
            print_msg(f"    feedback artifact: {feedback['artifact']}")
            rows = feedback.get("rows") or []
            if rows:
                print_msg(
                    f"    feedback rows: {len(rows)}, candidates: {len(feedback.get('mutation_candidates') or [])}"
                )


__all__ = ["AptCampaignCommandSet"]
