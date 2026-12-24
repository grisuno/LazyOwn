"""Single source for the targets a rendered command touches.

A chain step, retest replay or worker command can reference several targets
inside one line: bare IPs, CIDR sweeps and URLs. The CLI chain gate and the
autonomous-loop retest gate used to re-implement this extraction with two
drifting regexes, which produced false blocks (a URL whose host was in scope,
a /32 inside an authorized /24). This module owns the extraction once; callers
inject their own host/network decision so the policy stays per-surface while
the parsing stays single.

The extraction is deliberately conservative: only IPv4 literals, CIDR blocks
and URL hosts are treated as targets. Filenames, versions and bare words are
ignored so a command is never blocked for a token that is not a host.
"""

from __future__ import annotations

import ipaddress
import re
import shlex
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_IPV4_CIDR_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b")
_TRAILING_PUNCT = ".,;:)]}\"'"
_OPERATOR_SIDE_FLAGS = frozenset(
    {
        "--lhost",
        "-lhost",
        "--callback",
        "--callback-host",
        "--callback-ip",
        "--attacker",
        "--attacker-ip",
        "--c2-host",
        "--c2-ip",
        "--listen-ip",
        "--source-ip",
        "--bind-ip",
        "--bind",
    }
)
_OPERATOR_ASSIGN_RE = re.compile(r"^(?:--)?(?:lhost|callback_host|c2_host|attacker|bind_ip)=(\S+)$", re.IGNORECASE)


def operator_side_values(command: str) -> set[str]:
    """Return operator-side addresses passed via explicit listener flags.

    Chain steps and exploit invocations carry both the target (``--rhost``,
    positional host) and the operator callback address (``--lhost``,
    ``--callback-host``, ...). The callback address is authorized by the
    operator endpoint, not by the target task scope, so treating it as a
    target false-blocks every chain step. Only values attached to known
    operator-side flags are excluded here; bare hosts and target flags stay
    enforced.

    Args:
        command: Rendered command line.

    Returns:
        Lowercased operator-side address literals found on the line.
    """
    text = str(command or "")
    values: set[str] = set()
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    index = 0
    while index < len(tokens):
        token = str(tokens[index] or "")
        low = token.lower()
        if low in _OPERATOR_SIDE_FLAGS and index + 1 < len(tokens):
            candidate = str(tokens[index + 1] or "").strip("'\"").lower()
            if candidate:
                values.add(candidate)
            index += 2
            continue
        match = _OPERATOR_ASSIGN_RE.match(token)
        if match:
            candidate = str(match.group(1) or "").strip("'\"").lower()
            if candidate:
                values.add(candidate)
        index += 1
    return values


def _clean_url(raw: str) -> str:
    """Strip trailing punctuation a shell command may append to a URL."""
    return raw.rstrip(_TRAILING_PUNCT)


def extract_scope_targets(command: str, *, ignore_hosts: Iterable[str] = ()) -> tuple[list[str], list[str]]:
    """Return the distinct ``(hosts, networks)`` a command references.

    Args:
        command: Rendered command line about to run.
        ignore_hosts: Optional host literals to omit (operator-side callback
            addresses already classified by ``operator_side_values``).

    Returns:
        Two sorted lists: single hosts (IP literals and URL hostnames) and
        normalized CIDR networks. A network's base address is never also
        reported as a host. Empty lists when nothing host-like is present.
    """
    text = command or ""
    ignored = {str(host or "").strip().strip("'\"").lower() for host in ignore_hosts or ()}
    hosts: set[str] = set()
    networks: set[str] = set()

    for token in _IPV4_CIDR_RE.findall(text):
        if "/" in token:
            try:
                networks.add(str(ipaddress.ip_network(token, strict=False)))
            except ValueError:
                continue
            continue
        try:
            hosts.add(str(ipaddress.ip_address(token)))
        except ValueError:
            continue

    for raw_url in _URL_RE.findall(text):
        host = urlsplit(_clean_url(raw_url)).hostname or ""
        if not host:
            continue
        try:
            hosts.add(str(ipaddress.ip_address(host)))
        except ValueError:
            hosts.add(host.lower())

    for network in networks:
        hosts.discard(str(ipaddress.ip_network(network).network_address))
    if ignored:
        hosts = {host for host in hosts if host.lower() not in ignored}
        networks = {network for network in networks if network.lower() not in ignored}
    return sorted(hosts), sorted(networks)


def command_scope_refusal(
    command: str,
    check_host: Callable[[str], str],
    check_network: Callable[[str], str],
) -> str:
    """Return the first scope refusal for any target in ``command``.

    Networks are checked before hosts so a sweep is never authorized by
    the base address it happens to mention. A checker that raises is
    treated as a refusal (fail closed) with the exception text.

    Args:
        command: Rendered command line about to run.
        check_host: Callback returning a refusal string (empty when allowed).
        check_network: Callback returning a refusal string for a CIDR.

    Returns:
        The first non-empty refusal, truncated to 300 chars; empty when every
        referenced target is authorized.
    """
    hosts, networks = extract_scope_targets(command)
    for network in networks:
        try:
            refusal = str(check_network(network) or "")
        except Exception as exc:
            return f"scope check failed for network {network}: {exc}"[:300]
        if refusal:
            return refusal[:300]
    for host in hosts:
        try:
            refusal = str(check_host(host) or "")
        except Exception as exc:
            return f"scope check failed for {host}: {exc}"[:300]
        if refusal:
            return refusal[:300]
    return ""


def payload_scope_refusal(command: str) -> str:
    """Return the first scope refusal for a command under the payload scope.

    Single implementation of the operator-side scope gate for surfaces
    that carry no per-task scope store (beacon command queues, C2
    retest replays). Reads ``scope``, ``scope_deny`` and
    ``scope_enforcement`` from ``payload.json``; an unreadable payload
    fails closed.

    Args:
        command: Rendered command line about to run.

    Returns:
        The refusal text, or "" when authorized or enforcement is off.
    """
    try:
        from core.config import load_payload
        from core.scope_guard import (
            ScopeMode,
            normalize_scope,
            target_in_deny,
            target_in_scope,
        )

        payload = load_payload() or {}
        mode = ScopeMode.from_value(payload.get("scope_enforcement"))
        scope = normalize_scope(payload.get("scope"))
        deny = normalize_scope(payload.get("scope_deny"))
        if mode is ScopeMode.OFF or (not scope and not deny):
            return ""

        def _check_host(host: str) -> str:
            if deny and target_in_deny(host, deny):
                return f"scope denied: {host}"
            if scope and not target_in_scope(host, scope):
                return f"scope {host} not authorized"
            return ""

        return command_scope_refusal(command, _check_host, lambda _network: "")
    except Exception as exc:
        return f"scope check unavailable: {exc}"[:300]


def build_scope_authorizer(
    params: dict | None = None,
    scope_check: Callable[..., bool] | None = None,
) -> Callable[[str], str]:
    """Build the shared scope authorizer used by chain-executing surfaces.

    The CLI, retry runner, beacon pivot, epoch runner and gym matrix runner
    all execute chains outside the loop worker. They receive one callback
    with identical host/network refusal text so scope policy cannot drift
    between surfaces.

    Args:
        params: Payload mapping; loaded from ``payload.json`` when omitted.
        scope_check: Optional shell scope checker with the
            ``(command, target=..., force_offensive=...)`` signature.

    Returns:
        Callable that returns a refusal string for a rendered command, or
        an empty string when the command is authorized.
    """
    from core.scope_guard import (
        ScopeMode,
        network_denied,
        network_in_scope,
        normalize_scope,
        target_in_deny,
        target_in_scope,
    )

    payload = params
    if payload is None:
        try:
            from core.config import load_payload

            payload = load_payload() or {}
        except Exception as exc:
            message = f"scope check unavailable: {exc}"[:300]

            def _unavailable(_command: str) -> str:
                return message

            return _unavailable
    from core.signed_scope import apply_signed_scope

    payload = apply_signed_scope(payload)
    if payload.get("signed_scope_invalid"):
        return lambda _command: "signed scope invalid: fail-closed"
    mode = ScopeMode.from_value(payload.get("scope_enforcement"))
    entries = normalize_scope(payload.get("scope"))
    deny_entries = normalize_scope(payload.get("scope_deny"))
    checker = scope_check if callable(scope_check) else None

    def _check_host(host: str) -> str:
        if checker is not None:
            try:
                allowed = checker("apt_chain", target=host, force_offensive=True)
            except Exception as exc:
                return f"scope check failed for {host}: {exc}"
            return "" if allowed else f"scope denied: {host}"
        if mode is ScopeMode.OFF:
            return ""
        if deny_entries and target_in_deny(host, deny_entries):
            return f"scope denied: {host}"
        if entries and not target_in_scope(host, entries):
            return f"scope {host} not authorized"
        return ""

    def _check_network(network: str) -> str:
        if mode is ScopeMode.OFF or (not entries and not deny_entries):
            return ""
        if deny_entries and network_denied(network, deny_entries):
            return f"scope denied network: {network}"
        if mode is ScopeMode.ENFORCE and entries and not network_in_scope(network, entries):
            return f"scope network {network} not authorized"
        return ""

    def _authorize(command: str) -> str:
        return command_scope_refusal(command, _check_host, _check_network)

    return _authorize


__all__ = [
    "build_scope_authorizer",
    "command_scope_refusal",
    "extract_scope_targets",
    "operator_side_values",
    "payload_scope_refusal",
]
