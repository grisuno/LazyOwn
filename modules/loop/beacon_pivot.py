"""Operator-side pivot planning for the autonomous beacon loop.

When a beacon discovers private peers, the loop has two ways to move:

1. the beacon drives the move itself (``lateral:``/``proxy:`` capability
   commands), or
2. the operator pivots through the beacon's SOCKS listener and runs the
   lateral YAML arsenal locally (``apt_lateral_movement``), which is far
   richer than anything a minimal implant implements.

This module owns option 2. It is pure planning plus one executor:

- :func:`client_ip` turns a sanitized client id into the beacon address.
- :func:`parse_socks_ready` reads ``SOCKS_READY <port>`` from history.
- :func:`pivot_command` builds the ``socks:<port>`` capability command.
- :func:`write_proxychains` writes a per-session proxychains config.
- :func:`run_lateral` replays the ``apt_lateral_movement`` chain for one
  peer, optionally wrapped in proxychains.

No function decides authorization: the caller drops out-of-scope peers
before anything is planned or executed.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

DEFAULT_SOCKS_PORT = 1080
LATERAL_CHAIN = "apt_lateral_movement"
PROXYCHAINS_CONF_NAME = "proxychains_lateral.conf"

SOCKS_READY_PREFIX = "SOCKS_READY"
PROXY_READY_PREFIX = "PROXY_READY"

_SOCKS_RE = re.compile(r"SOCKS_READY\s+(\d{1,5})", re.IGNORECASE)
_PROXY_RE = re.compile(r"Proxy started:\s*(\S+)\s*->\s*(\S+)", re.IGNORECASE)
_CLIENT_IP_RE = re.compile(r"(\d{1,3}_\d{1,3}_\d{1,3}_\d{1,3})")


def client_ip(client_id: str) -> str:
    """Return the IPv4 address embedded in a sanitized client id.

    Args:
        client_id: Sanitized beacon id (``beacon_10_0_0_5_<hash>``).

    Returns:
        Dotted IPv4 literal, or an empty string when none is present.
    """
    match = _CLIENT_IP_RE.search(str(client_id or ""))
    return match.group(1).replace("_", ".") if match else ""


def parse_socks_ready(records: list[dict]) -> int | None:
    """Return the latest port a beacon announced as a SOCKS listener.

    Args:
        records: Beacon history records (oldest first).

    Returns:
        The port from the last ``SOCKS_READY <port>`` line, or ``None``.
    """
    port: int | None = None
    for record in records or ():
        if not isinstance(record, dict):
            continue
        output = str(record.get("output", "") or "")
        for match in _SOCKS_RE.finditer(output):
            value = int(match.group(1))
            if 0 < value < 65536:
                port = value
    return port


def parse_proxy_ready(records: list[dict]) -> list[tuple[str, str]]:
    """Return ``(listen, target)`` pairs announced by a C beacon proxy.

    Args:
        records: Beacon history records (oldest first).

    Returns:
        Deduplicated ``(listenAddress, targetAddress)`` pairs, newest last.
    """
    pairs: list[tuple[str, str]] = []
    for record in records or ():
        if not isinstance(record, dict):
            continue
        output = str(record.get("output", "") or "")
        for match in _PROXY_RE.finditer(output):
            pair = (match.group(1).strip(), match.group(2).strip())
            if pair not in pairs:
                pairs.append(pair)
    return pairs


def pivot_command(socks_port: int) -> str:
    """Return the capability command that starts a beacon SOCKS listener.

    Args:
        socks_port: Port the beacon should bind.

    Returns:
        ``socks:<port>``.
    """
    return f"socks:{max(1, min(int(socks_port), 65535))}"


def stop_command(socks_port: int) -> str:
    """Return the capability command that stops a beacon SOCKS listener.

    Args:
        socks_port: Port the beacon bound.

    Returns:
        ``stop_socks:<port>``.
    """
    return f"stop_socks:{max(1, min(int(socks_port), 65535))}"


def write_proxychains(
    sessions_dir: Path,
    proxy_host: str,
    proxy_port: int,
    *,
    name: str = PROXYCHAINS_CONF_NAME,
) -> Path | None:
    """Write a session-local proxychains config pointing at the pivot.

    Args:
        sessions_dir: Sessions directory (log/loot home).
        proxy_host: Beacon address reachable by the operator.
        proxy_port: Beacon SOCKS port.
        name: Config filename under ``sessions_dir``.

    Returns:
        The config path on success, ``None`` when the host is empty or the
        file cannot be written.
    """
    host = str(proxy_host or "").strip()
    try:
        port = int(proxy_port)
    except (TypeError, ValueError):
        return None
    if not host or not (0 < port < 65536):
        return None
    target = Path(sessions_dir) / name
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "strict_chain\n"
            "proxy_dns\n"
            "tcp_read_time_out 15000\n"
            "tcp_connect_time_out 8000\n"
            "[ProxyList]\n"
            f"socks5 {host} {port}\n",
            encoding="utf-8",
        )
        return target
    except OSError:
        return None


def proxychains_filter(config: Path):
    """Return a command filter that wraps every chain step with proxychains.

    Args:
        config: Proxychains config path from :func:`write_proxychains`.

    Returns:
        Callable ``(command) -> command``.
    """
    quoted = shlex.quote(str(config))
    return lambda command: f"proxychains4 -q -f {quoted} {command}"


def _run_shell(command: str) -> str:
    """Execute one rendered chain step and return its combined output.

    Args:
        command: Shell command line.

    Returns:
        Captured stdout/stderr, or the error text when execution fails.
    """
    try:
        from core.safe_exec import safe_run_shell

        completed = safe_run_shell(
            command,
            allow=True,
            reason="beacon lateral chain step",
        )
    except Exception as exc:
        return f"[error] {exc}"
    return (completed.stdout or "") + (completed.stderr or "")


def run_lateral(
    peer: str,
    *,
    sessions_dir: Path,
    pivot_host: str = "",
    pivot_port: int = 0,
    log=None,
) -> object | None:
    """Run the lateral chain against one peer, optionally through the pivot.

    Args:
        peer: In-scope peer IPv4 literal (or host the chain understands).
        sessions_dir: Sessions directory (config + artefacts).
        pivot_host: Beacon SOCKS address; empty runs the chain directly.
        pivot_port: Beacon SOCKS port.
        log: Optional ``log(line)`` callable.

    Returns:
        The :class:`modules.chain_runner.ChainRunResult`, or ``None`` when
        the chain is unavailable.
    """
    from modules.chain_registry import get as get_chain
    from modules.chain_runner import ChainRunner

    chain = get_chain(LATERAL_CHAIN)
    if chain is None:
        if log:
            log(f"[beacon_loop] lateral chain {LATERAL_CHAIN} unavailable")
        return None
    command_filter = None
    if pivot_host and pivot_port:
        config = write_proxychains(sessions_dir, pivot_host, pivot_port)
        if config is not None:
            command_filter = proxychains_filter(config)
            if log:
                log(f"[beacon_loop] lateral via pivot {pivot_host}:{pivot_port} -> {peer}")
    tokens = {"target": str(peer), "lhost": "127.0.0.1", "lport": "4444"}
    if log:
        log(f"[beacon_loop] running lateral chain {LATERAL_CHAIN} against {peer}")
    from core.command_scope import build_scope_authorizer

    runner = ChainRunner(
        chain,
        tokens=tokens,
        executor=_run_shell,
        command_filter=command_filter,
        pace=False,
        authorize=build_scope_authorizer(),
    )
    result = runner.run()
    if log:
        steps = getattr(result, "steps", []) or []
        ok_steps = sum(1 for step in steps if getattr(step, "status", "") == "ok")
        log(f"[beacon_loop] lateral chain {peer} ok={getattr(result, 'ok', False)} steps_ok={ok_steps}/{len(steps)}")
    return result


__all__ = [
    "DEFAULT_SOCKS_PORT",
    "LATERAL_CHAIN",
    "PROXYCHAINS_CONF_NAME",
    "PROXY_READY_PREFIX",
    "SOCKS_READY_PREFIX",
    "client_ip",
    "parse_proxy_ready",
    "parse_socks_ready",
    "pivot_command",
    "proxychains_filter",
    "run_lateral",
    "stop_command",
    "write_proxychains",
]
