"""Masquerade shell commands: fake-stack shield and machine-wide proxy."""

from __future__ import annotations

import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg, print_succ, print_warn


class MasqueradeCommandSet(LazyOwnCommandSet):
    """Operate the behavioral masquerade shield and its machine-wide proxy."""

    phase = "defense_evasion"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_masquerade(self, line):
        """Present a fake technology stack against protocol fingerprinting.

        Banners are not the only leak: HTTP header order, status codes on
        malformed requests, the TLS handshake (JA4/JA4S) and nmap protocol
        probes still betray the real stack. The masquerade lies instead of
        hiding: it answers with the header order, Server/X-Powered-By
        values, error-page styles and TLS cipher preferences of an
        outdated, unrelated stack, so autonomous scanners waste cycles on
        vectors that do not exist.

        The C2 dashboard and its decoy pages are shaped automatically when
        ``orchestrator.masquerade.enabled`` is on. The proxy extends the
        same shield to every configured port of the operator endpoint
        (sinkhole + optional reverse proxy for allowed operator IPs).

        Usage:
            masquerade status          config summary and live state
            masquerade profiles        list the fake-stack profiles
            masquerade show <profile>  preview one profile presentation
            masquerade proxy start     start the machine-wide proxy
            masquerade proxy stop      stop the proxy listeners
            masquerade proxy status    live proxy state

        Config (payload.json -> orchestrator.masquerade):
            enabled, profile (tomcat9|iis85|nginx125|generic) and the
            proxy sub-mapping (enabled, bind, ports, tls_ports, backends,
            operator_allowlist, tarpit_ms, read_timeout_sec).
        """
        from modules import masquerade_proxy
        from modules.orchestrator_config import masquerade_config

        args = shlex.split(line.strip()) if line.strip() else []
        if not args:
            print_msg("Usage: masquerade status|profiles|show <profile>|proxy start|stop|status")
            return
        action = args[0]
        if action == "status":
            self._print_config_status(masquerade_config(), masquerade_proxy.shared_manager())
            return
        if action == "profiles":
            self._print_profiles()
            return
        if action == "show":
            if len(args) < 2:
                print_error("show expects a profile name (masquerade show tomcat9)")
                return
            self._print_profile_preview(args[1])
            return
        if action == "proxy":
            sub = args[1] if len(args) > 1 else "status"
            manager = masquerade_proxy.shared_manager()
            if sub == "start":
                status = manager.start(masquerade_config())
                if status.get("running"):
                    print_succ(f"masquerade proxy serving ports {status['ports']}")
                else:
                    print_warn("masquerade proxy not serving any port (check config)")
                return
            if sub == "stop":
                manager.stop()
                print_succ("masquerade proxy stopped")
                return
            if sub == "status":
                self._print_proxy_status(manager)
                return
            print_error(f"unknown proxy action: {sub}")
            return
        print_error(f"unknown action: {action}")

    def _print_config_status(self, config: dict, manager) -> None:
        """Print the merged masquerade config and live state.

        Args:
            config: Resolved ``masquerade_config()`` mapping.
            manager: The shared proxy manager for live state.
        """
        enabled = bool(config.get("enabled", False))
        profile = str(config.get("profile", "") or "")
        print_msg(f"shield enabled: {enabled} (profile: {profile})")
        proxy_cfg = dict(config.get("proxy") or {})
        print_msg(
            "proxy: enabled={enabled} bind={bind!r} ports={ports} tls={tls}".format(
                enabled=bool(proxy_cfg.get("enabled", False)),
                bind=str(proxy_cfg.get("bind", "") or "auto(lhost)"),
                ports=proxy_cfg.get("ports") or [],
                tls=proxy_cfg.get("tls_ports") or [],
            )
        )
        backends = proxy_cfg.get("backends") or {}
        for port, target in sorted(backends.items(), key=lambda item: int(item[0])):
            print_msg(f"  backend {port} -> {target[0]}:{target[1]}")
        if not backends:
            print_msg("  backends: none (every port serves the fake stack)")
        state = manager.status()
        print_msg(f"proxy running: {state.get('running', False)} ports: {state.get('ports', [])}")

    def _print_profiles(self) -> None:
        """Print the fake-stack profile catalogue."""
        from core.masquerade_profiles import MASQUERADE_PROFILES, DEFAULT_PROFILE_NAME

        for name, profile in MASQUERADE_PROFILES.items():
            marker = "*" if name == DEFAULT_PROFILE_NAME else " "
            server = profile.server_header or "(no Server header)"
            print_msg(f"{marker} {name:10s} server={server:20s} powered_by={profile.powered_by or '-'}")

    def _print_profile_preview(self, name: str) -> None:
        """Print a sample raw response rendered by one profile.

        Args:
            name: Profile key (``tomcat9``, ``iis85``, ...).
        """
        from core.masquerade_profiles import profile_names, profile_summary, render_raw_response, resolve_profile

        if name not in profile_names():
            print_error(f"unknown profile: {name} (known: {', '.join(profile_names())})")
            return
        profile = resolve_profile(name)
        raw = render_raw_response(profile, 404)
        head, _, body = raw.partition(b"\r\n\r\n")
        print_msg(f"--- {name} 404 response preview ---")
        print_msg(head.decode("utf-8", errors="replace"))
        print_msg(f"body: {body.decode('utf-8', errors='replace')[:160]}...")
        print_msg(f"tls ciphers: {profile_summary(profile)['tls_ciphers']}")

    def _print_proxy_status(self, manager) -> None:
        """Print the live proxy manager state.

        Args:
            manager: The shared proxy manager.
        """
        state = manager.status()
        if state.get("running"):
            print_succ(f"masquerade proxy running on ports {state.get('ports', [])}")
        else:
            print_warn("masquerade proxy is not running")
        for key in ("profile", "configured_ports", "tls_ports", "backends", "tarpit_ms", "read_timeout_sec"):
            print_msg(f"{key}: {state.get(key)}")
