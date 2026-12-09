"""CORS origin allowlist policy for the LazyOwn C2 web layer.

Contract: this module owns the single source of truth for which origins the
C2 web layer and its Socket.IO transport are willing to serve.

Invariants:

1. The wildcard ``"*"`` is never permitted; an empty allowlist is allowed
   only when ``env != "PROD"`` and falls back to the loopback aliases,
   ``lhost`` and every local interface address (so browsing the C2 at
   ``https://<lan-ip>:<c2_port>`` keeps the xterm.js socket alive).
2. CSV strings are split on comma, trimmed, and empty tokens skipped.
3. ``"*"`` tokens inside a CSV are silently dropped (defence in depth).
4. ``is_allowed(origin)`` matches by ``scheme://hostname:port``: an entry
   without an explicit port only matches the scheme's default port, so a
   page served from another port on an allowed host is never accepted.
5. ``origins_for_socketio()`` returns the allowlist expanded with the
   configured ``c2_port`` and the common C2 ports so flask-socketio's
   exact-match check on the ``Origin`` header passes for the xterm.js
   and beacon clients.
6. The policy is intentionally immutable: ``resolve_origins()`` can be
   called repeatedly and returns a fresh list each time.

Config keys owned:

- ``env`` (string, default ``"DEV"``)
- ``lhost`` (string, used for the dev fallback)
- ``c2_port`` (int, used to expand the socketio allowlist)
- ``c2_allowed_origins`` (string CSV or list of strings, default ``""``)
"""

from __future__ import annotations

import socket
from collections.abc import Iterable
from urllib.parse import urlsplit

_DEFAULT_SOCKETIO_PORTS: tuple[int, ...] = (
    443,
    5000,
    5001,
    8000,
    8080,
    8443,
    8888,
    9000,
)


class CorsConfigError(ValueError):
    """Raised when the CORS configuration is invalid for the current env."""


class CorsPolicy:
    """Immutable CORS allowlist derived from the LazyOwn runtime config.

    Args:
        env: Runtime environment tag, usually ``"PROD"`` or ``"DEV"``.
        lhost: Loopback or operator-side address used for the dev fallback.
        allowed_origins: Either a CSV string or a sequence of origins.
        c2_port: Optional C2 port used to expand the Socket.IO allowlist.
        extra_socketio_ports: Optional additional ports to include in the
            Socket.IO expansion. Defaults to the common C2 ports.
    """

    __slots__ = (
        "_env",
        "_lhost",
        "_raw_origins",
        "_c2_port",
        "_extra_socketio_ports",
    )

    def __init__(
        self,
        env: str,
        lhost: str,
        allowed_origins: str | Iterable[str] | None,
        c2_port: int | None = None,
        extra_socketio_ports: Iterable[int] | None = None,
    ) -> None:
        self._env = (env or "DEV").upper()
        self._lhost = lhost or ""
        self._raw_origins = allowed_origins
        self._c2_port = int(c2_port) if c2_port else None
        self._extra_socketio_ports = tuple(extra_socketio_ports) if extra_socketio_ports else ()

    @property
    def env(self) -> str:
        """Return the normalized environment tag (``"PROD"`` or ``"DEV"``)."""
        return self._env

    def resolve_origins(self) -> list[str]:
        """Return the validated allowlist of origins for the current env.

        Returns:
            A list of origins such as ``["https://c2.example"]``.

        Raises:
            CorsConfigError: when ``env`` is ``"PROD"`` and the resolved
                allowlist is empty.
        """
        candidates = self._collect_candidates()
        cleaned = self._clean(candidates)
        if not cleaned and self._env == "PROD":
            raise CorsConfigError(
                "c2_allowed_origins must be configured in PROD; "
                "set it in payload.json (CSV or list of full origin URLs)."
            )
        if not cleaned:
            cleaned = self._dev_fallback()
        return list(cleaned)

    def origins_for_socketio(self) -> list[str]:
        """Return the allowlist to feed ``flask_socketio.SocketIO``.

        ``flask_socketio`` does an exact match between the request
        ``Origin`` header and the list passed as ``cors_allowed_origins``.
        The browser typically sends the full origin including the port
        (e.g. ``https://127.0.0.1:5000``), so this method expands the
        policy with the configured ``c2_port`` and the common C2 ports
        so the WebSocket upgrade succeeds.

        Returns:
            A deduplicated list of origins with explicit ports.
        """
        base = self.resolve_origins()
        expanded: list[str] = []
        for origin in base:
            expanded.append(origin)
            host = _host_of(origin)
            if not host:
                continue
            for port in self._socketio_ports():
                candidate = f"{_scheme_of(origin)}://{host}:{port}"
                if candidate not in expanded:
                    expanded.append(candidate)
        return expanded

    def is_allowed(self, origin: str | None) -> bool:
        """Return ``True`` if ``origin`` matches any allowed entry.

        Args:
            origin: The ``Origin`` header from the incoming request.

        Returns:
            ``True`` when the origin is in the allowlist (same scheme, host
            and port), ``False`` otherwise.
        """
        if not origin:
            return False
        try:
            allowed = self.resolve_origins()
        except CorsConfigError:
            return False
        for entry in allowed:
            if _origin_matches(entry, origin):
                return True
        return False

    def _socketio_ports(self) -> tuple[int, ...]:
        ports: list[int] = list(self._extra_socketio_ports)
        if self._c2_port and self._c2_port not in ports:
            ports.append(self._c2_port)
        for port in _DEFAULT_SOCKETIO_PORTS:
            if port not in ports:
                ports.append(port)
        return tuple(ports)

    def _collect_candidates(self) -> list[str]:
        raw = self._raw_origins
        if raw is None or raw == "":
            return []
        if isinstance(raw, str):
            return [token for token in raw.split(",")]
        return list(raw)

    @staticmethod
    def _clean(candidates: Iterable[str]) -> list[str]:
        seen: list[str] = []
        for token in candidates:
            value = token.strip()
            if not value or value == "*":
                continue
            if value not in seen:
                seen.append(value)
        return seen

    def _dev_fallback_origins(self) -> list[str]:
        host = self._lhost.strip() or "127.0.0.1"
        aliases = [host]
        for extra in ("127.0.0.1", "localhost"):
            if extra not in aliases:
                aliases.append(extra)
        for address in _local_interface_addresses():
            if address not in aliases:
                aliases.append(address)
        origins: list[str] = []
        for scheme in ("http", "https"):
            for alias in aliases:
                origins.append(f"{scheme}://{alias}")
                if self._c2_port:
                    origins.append(f"{scheme}://{alias}:{self._c2_port}")
        return origins

    def _dev_fallback(self) -> list[str]:
        return list(self._dev_fallback_origins())


def _local_interface_addresses() -> list[str]:
    """Return the IPv4 addresses bound to this host's network interfaces.

    The DEV fallback needs these so a browser pointed at the C2 through a
    LAN, Docker or libvirt bridge address is still accepted by the
    Socket.IO origin check (the operator rarely browses ``lhost`` itself).

    Returns:
        A de-duplicated list of IPv4 literals; empty when discovery fails.
    """
    addresses: list[str] = []
    try:
        import psutil

        for interface in psutil.net_if_addrs().values():
            for entry in interface:
                if entry.family == socket.AF_INET and entry.address:
                    if entry.address not in addresses:
                        addresses.append(entry.address)
    except Exception:
        addresses = []
    if not addresses:
        try:
            _, _, host_addresses = socket.gethostbyname_ex(socket.gethostname())
            addresses = [address for address in host_addresses if address]
        except Exception:
            addresses = []
    return addresses


def _origin_matches(allowed: str, candidate: str) -> bool:
    """Return ``True`` if ``candidate`` matches ``allowed`` exactly.

    Args:
        allowed: A configured origin like ``"https://c2.example:8443"``.
        candidate: The ``Origin`` header value to check.

    Returns:
        ``True`` when scheme, hostname and effective port match. An entry
        without an explicit port means the scheme default.
    """
    try:
        a = urlsplit(allowed)
        c = urlsplit(candidate)
    except ValueError:
        return False
    if not a.scheme or not a.hostname:
        return False
    if a.scheme.lower() != c.scheme.lower():
        return False
    if a.hostname.lower() != (c.hostname or "").lower():
        return False
    return _effective_port(a) == _effective_port(c)


def _effective_port(parts) -> int | None:
    """Return the explicit port or the scheme default for a split URL.

    Args:
        parts: Result of :func:`urllib.parse.urlsplit`.

    Returns:
        The port number, or None when unknown/invalid.
    """
    try:
        if parts.port is not None:
            return parts.port
    except ValueError:
        return None
    return {"http": 80, "https": 443}.get(parts.scheme.lower())


def _scheme_of(origin: str) -> str:
    try:
        return urlsplit(origin).scheme or "https"
    except ValueError:
        return "https"


def _host_of(origin: str) -> str:
    try:
        return urlsplit(origin).hostname or ""
    except ValueError:
        return ""


__all__ = ["CorsConfigError", "CorsPolicy"]
