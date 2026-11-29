"""Deception shell commands: alert escalation and honeytoken tripwires."""

from __future__ import annotations

import shlex
import time

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg, print_succ, print_warn


class DeceptionCommandSet(LazyOwnCommandSet):
    """Operate the three deception layers and their intrusion alerts."""

    phase = "defense_evasion"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_deception(self, line):
        """Intrusion alerts raised by the deception layers.

        Every honeytoken touch, decoy hit or tarpit entry is a possible
        intrusion in progress: this command reads the shared alert
        ledger (``sessions/deception_alerts.jsonl``) that all layers
        write to (console, loop worker board and operator C2 channels
        receive each alert live).

        Usage:
            deception alerts [layer] [--limit N]   recent alerts (filter: honeytoken|decoy|tarpit)
            deception status                       per-layer state summary
            deception test [layer]                 fire one synthetic alert (sinks check)
        """
        from modules import deception_alerts

        args = shlex.split(line.strip()) if line.strip() else []
        action = args[0] if args else "status"
        if action == "alerts":
            layer = ""
            limit = 20
            index = 1
            while index < len(args):
                if args[index] == "--limit" and index + 1 < len(args):
                    try:
                        limit = max(1, int(args[index + 1]))
                    except ValueError:
                        print_error("--limit expects a number")
                        return
                    index += 2
                    continue
                if not layer:
                    layer = args[index].lower()
                index += 1
            if layer and layer not in deception_alerts.LAYERS:
                print_error(f"unknown layer: {layer} (known: {', '.join(deception_alerts.LAYERS)})")
                return
            rows = deception_alerts.read_alerts(limit=limit, layer=layer)
            if not rows:
                print_msg("no alerts recorded yet — silence is good")
                return
            for row in rows:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(row.get("ts", 0) or 0)))
                print_msg(
                    f"{stamp} [{row.get('severity', '?')}] {row.get('layer', '?')}: "
                    f"{row.get('source', '?')} peer={row.get('peer', '?')} {row.get('detail', '')}"
                )
            return
        if action == "status":
            cfg = deception_alerts.config()
            from modules import honeytokens, masquerade_proxy

            proxy_state = masquerade_proxy.shared_manager().status()
            honey_state = honeytokens.status()
            print_msg(f"deception escalation: enabled={cfg.get('enabled')} cooldown={cfg.get('cooldown_sec')}s")
            print_msg(f"notify channels: {cfg.get('notify_channels') or '(console + worker board only)'}")
            print_msg(f"proxy shield running: {proxy_state.get('running')} ports={proxy_state.get('ports')}")
            print_msg(
                f"honeytokens planted: {len(honey_state.get('planted') or [])} watching={honey_state.get('watching')}"
            )
            return
        if action == "test":
            layer = args[1] if len(args) > 1 else "decoy"
            if layer not in deception_alerts.LAYERS:
                print_error(f"unknown layer: {layer}")
                return
            fired = deception_alerts.emit_alert(
                layer, "synthetic test", peer="127.0.0.1", detail="operator sink check", severity="info"
            )
            if fired:
                print_succ("test alert emitted to every sink (ledger, worker board, channels, console)")
            else:
                print_warn("alert suppressed (cooldown or disabled) — check deception config")
            return
        print_error(f"unknown action: {action}")

    @cmd2.with_category(miscellaneous_category)
    def do_honeytokens(self, line):
        """Honeytoken tripwires: fake secrets that alert on first touch.

        Files that no legitimate user should open (legacy AWS keys, a
        stale kubeconfig, an old deploy SSH key, a backup credentials
        sheet, a deprecated .env) are planted on this machine. Any
        access — open, read or modify — escalates as a possible live
        intrusion through the deception backbone.

        Usage:
            honeytokens plan                   preview what would be planted
            honeytokens plant                  write the tokens (never overwrites)
            honeytokens list                   planted tokens + hashes
            honeytokens watch start|stop       live file-access alerting
            honeytokens alerts                 alert ledger hint
            honeytokens remove                 delete untouched tokens (modified ones are KEPT and reported)
        """
        from modules import honeytokens
        from modules.orchestrator_config import honeytokens_config

        args = shlex.split(line.strip()) if line.strip() else []
        action = args[0] if args else "list"
        if action == "plan":
            cfg = honeytokens_config()
            for item in honeytokens.build_tokens(cfg):
                if item.get("skipped"):
                    print_warn(f"{item['kind']}: skipped ({item['skipped']})")
                else:
                    print_msg(f"{item['kind']} -> {item['path']}")
            return
        if action == "plant":
            cfg = honeytokens_config()
            if not cfg.get("enabled") and "--force" not in args:
                print_warn(
                    "honeytokens disabled in orchestrator config (orchestrator.honeytokens.enabled); use --force to plant anyway"
                )
                return
            planted = honeytokens.plant(cfg)
            print_succ(f"planted {len(planted)} token(s); starting watcher")
            honeytokens.shared_watcher().stop()
            honeytokens.shared_watcher().start()
            return
        if action == "list":
            state = honeytokens.status()
            rows = state.get("planted") or []
            if not rows:
                print_msg("no tokens planted")
                return
            for row in rows:
                print_msg(f"{row.get('id')} [{row.get('kind')}] {row.get('path')}")
            print_msg(f"watching: {state.get('watching')}")
            return
        if action == "watch":
            sub = args[1] if len(args) > 1 else "start"
            watcher = honeytokens.shared_watcher()
            if sub == "start":
                if watcher.running:
                    print_msg("watcher already running")
                elif watcher.start():
                    print_succ("honeytoken watcher active")
                return
            if sub == "stop":
                watcher.stop()
                print_succ("watcher stopped")
                return
            print_error(f"unknown watch action: {sub}")
            return
        if action == "alerts":
            print_msg(f"alert ledger: {honeytokens.ALERTS_LEDGER_HINT} (run 'deception alerts honeytoken')")
            return
        if action == "remove":
            outcomes = honeytokens.remove()
            for row in outcomes:
                result = row.get("result")
                path = row.get("path")
                if result == "removed":
                    print_succ(f"removed {row.get('kind')} {path}")
                elif result == "left_modified":
                    print_error(f"KEPT {path}: content modified after planting — investigate before deleting")
                elif result == "missing":
                    print_warn(f"already gone: {path}")
                else:
                    print_error(f"{result}: {path}")
            return
        print_error(f"unknown action: {action}")
