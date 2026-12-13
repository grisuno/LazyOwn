"""Live C2 endpoint discovery for the operator console.

The console must follow the *running* C2, not a value persisted days
ago: ``payload.json`` describes where the local C2 binds and
``.c2_credentials.txt`` rotates on every C2 boot. This module is the one
place that resolves both, so the connect dialog and the startup backend
never disagree.

Resolution contracts:

- URL: a saved URL wins when its host is loopback, equals the configured
  C2 host, or answers a short TCP probe. Otherwise the address from
  ``payload.json`` (``c2_bind_address``, then ``lhost``, then loopback,
  on ``c2_port``) is used so a stale saved host cannot trap the console.
- Credentials: the live credentials file wins over persisted settings,
  mirroring :mod:`modules.c2_credentials` (single source of truth).
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_C2_PORT: int = 4444
DEFAULT_C2_HOST: str = "127.0.0.1"
PROBE_TIMEOUT_SECONDS: float = 0.4
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
PAYLOAD_FILENAME: str = "payload.json"
CERT_FILENAME: str = "cert.pem"
KEY_FILENAME: str = "key.pem"


def load_payload(project_root: Path) -> dict:
    """Read ``payload.json`` from ``project_root``.

    Args:
        project_root: LazyOwn repository root.

    Returns:
        The parsed mapping, or an empty dict when missing or invalid.
    """
    try:
        data = json.loads((Path(project_root) / PAYLOAD_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def configured_host(payload: dict) -> str:
    """Return the C2 bind host: ``c2_bind_address``, then ``lhost``, then loopback.

    Args:
        payload: Parsed ``payload.json`` mapping.

    Returns:
        A non-empty host string.
    """
    for key in ("c2_bind_address", "lhost"):
        value = str(payload.get(key, "") or "").strip()
        if value:
            return value
    return DEFAULT_C2_HOST


def configured_port(payload: dict) -> int:
    """Return ``c2_port`` coerced to int, falling back to the default.

    Args:
        payload: Parsed ``payload.json`` mapping.

    Returns:
        The C2 HTTP(S) port.
    """
    try:
        return int(payload.get("c2_port") or DEFAULT_C2_PORT)
    except (TypeError, ValueError):
        return DEFAULT_C2_PORT


def configured_scheme(project_root: Path) -> str:
    """Return ``https`` when the local TLS pair exists, else ``http``.

    Args:
        project_root: LazyOwn repository root.

    Returns:
        The URL scheme matching what ``lazyc2.py`` will serve.
    """
    root = Path(project_root)
    tls_pair = (root / CERT_FILENAME).is_file() and (root / KEY_FILENAME).is_file()
    return "https" if tls_pair else "http"


def payload_base_url(project_root: Path) -> str:
    """Build the C2 URL declared by ``payload.json``.

    Args:
        project_root: LazyOwn repository root.

    Returns:
        ``scheme://host:port`` for the configured C2.
    """
    payload = load_payload(project_root)
    return f"{configured_scheme(project_root)}://{configured_host(payload)}:{configured_port(payload)}"


def _host_reachable(host: str, port: int) -> bool:
    """TCP-probe ``host:port`` with a short timeout.

    Args:
        host: Hostname or IP literal.
        port: TCP port.

    Returns:
        True when a connection could be opened.
    """
    try:
        with socket.create_connection((host, port), timeout=PROBE_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


def resolve_base_url(project_root: Path, saved_url: str) -> str:
    """Return the C2 URL the console should connect to.

    Args:
        project_root: LazyOwn repository root.
        saved_url: URL persisted from the previous session.

    Returns:
        The saved URL when it is loopback, matches the configured host or
        is reachable; otherwise the URL from ``payload.json``.
    """
    derived = payload_base_url(project_root)
    saved = (saved_url or "").strip()
    if not saved:
        return derived
    parsed = urlparse(saved)
    host = parsed.hostname or ""
    if not host:
        return derived
    if host in LOOPBACK_HOSTS:
        return saved
    configured = configured_host(load_payload(project_root))
    if host == configured:
        return saved
    default_port = 443 if parsed.scheme == "https" else 80
    if _host_reachable(host, parsed.port or default_port):
        return saved
    return derived


def resolve_credentials(
    project_root: Path,
    saved_username: str,
    saved_password: str,
) -> tuple[str, str, str]:
    """Return ``(username, password, source)`` for the teamserver login.

    Args:
        project_root: LazyOwn repository root.
        saved_username: Username persisted in settings.
        saved_password: Password persisted in settings.

    Returns:
        The live credentials-file pair when present, else the saved pair,
        else empty strings. ``source`` names where the pair came from.
    """
    from lazygui.config.c2_credentials import load_c2_credentials

    live = load_c2_credentials(Path(project_root))
    if live.loaded:
        return live.username, live.password, "credentials file"
    if saved_username and saved_password:
        return saved_username, saved_password, "saved settings"
    return "", "", "none"


__all__ = [
    "DEFAULT_C2_HOST",
    "DEFAULT_C2_PORT",
    "LOOPBACK_HOSTS",
    "configured_host",
    "configured_port",
    "configured_scheme",
    "load_payload",
    "payload_base_url",
    "resolve_base_url",
    "resolve_credentials",
]
