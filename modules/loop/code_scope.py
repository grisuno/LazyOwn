"""Scope gate for code-mode (lazymode) scripts.

Code mode runs one model-authored Python script in a subprocess: the
command guard sees only the script invocation, never the hosts the
script connects to. This module extracts host literals from the script
(IPv4 addresses and URL hosts, bounded and deduped) and checks every one
against the task scope with the same :func:`scope_allows_target` helper
the worker uses for command targets.

Loopback and the operator endpoint (``lhost``/``c2_host`` from
``payload.json``) are never targets, so they stay allowed. The check is
deliberately fail-closed: an unusable scope store denies the script
instead of letting it run unguarded.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

MAX_HOSTS = 50
MAX_SCRIPT_CHARS = 200_000
SCOPE_CHECK_ERROR_HOST = "scope-check-error"

_IPV4_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_URL_HOST_RE = re.compile(r"[a-z][a-z0-9+.-]*://([^/\s'\"\)\]}]+)", re.IGNORECASE)
_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_OPERATOR_KEYS = ("lhost", "c2_host", "callback_host")


def _normalise_host(raw: str) -> str:
    """Return a lowercase bare host from a URL authority or IP literal."""
    host = (raw or "").strip().lower()
    if host.startswith("["):
        host = host.split("]")[0].lstrip("[")
    elif ":" in host:
        host = host.split(":")[0]
    return host.rstrip(".")


def _is_valid_host(host: str) -> bool:
    """Return whether a host string is a valid IP literal or hostname."""
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return bool(_HOSTNAME_RE.match(host))


def extract_hosts(script: str) -> list[str]:
    """Extract unique host literals from a code-mode script.

    Args:
        script: Python source the model wants to run.

    Returns:
        IPv4 literals and URL hosts in first-seen order, validated and
        deduped, capped at :data:`MAX_HOSTS`.
    """
    text = (script or "")[:MAX_SCRIPT_CHARS]
    candidates = [match.group(1) for match in _URL_HOST_RE.finditer(text)]
    candidates.extend(match.group(0) for match in _IPV4_RE.finditer(text))
    hosts: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        host = _normalise_host(raw)
        if host in seen or not _is_valid_host(host):
            continue
        seen.add(host)
        hosts.append(host)
        if len(hosts) >= MAX_HOSTS:
            break
    return hosts


def _is_local(host: str) -> bool:
    """Return whether a host is loopback/unspecified (never a target)."""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def operator_hosts(values: dict[str, Any] | None = None) -> set[str]:
    """Return the operator endpoint hosts from payload-style values."""
    values = values or {}
    hosts = set()
    for key in _OPERATOR_KEYS:
        value = _normalise_host(str(values.get(key, "") or ""))
        if value:
            hosts.add(value)
    return hosts


def out_of_scope_hosts(task_id: str, store: Any, script: str, payload: dict[str, Any] | None = None) -> list[str]:
    """Return host literals in a script that the task scope does not allow.

    Args:
        task_id: Owning task whose scope rules apply.
        store: Task store exposing ``get(task_id)``.
        script: Python source the model wants to run.
        payload: Optional payload mapping for the operator endpoint hosts.

    Returns:
        Denied hosts in first-seen order; empty when the script may run.
        On an unusable scope check the sentinel
        :data:`SCOPE_CHECK_ERROR_HOST` is returned (fail-closed).
    """
    try:
        from modules.lazy_loop import scope_allows_target

        allowed_extra = operator_hosts(payload)
        denied = []
        for host in extract_hosts(script):
            if _is_local(host) or host in allowed_extra:
                continue
            allowed, _reason = scope_allows_target(task_id, store, host)
            if not allowed:
                denied.append(host)
        return denied
    except Exception:
        return [SCOPE_CHECK_ERROR_HOST]


__all__ = [
    "MAX_HOSTS",
    "SCOPE_CHECK_ERROR_HOST",
    "extract_hosts",
    "operator_hosts",
    "out_of_scope_hosts",
]
