"""Masquerade wiring for the C2 HTTP surface.

Single contract for presenting the C2 (and its decoy pages) as a fake
technology stack: an ``after_request`` hook reshapes every response
header set (``Server``, ``X-Powered-By``, header order), a werkzeug
request-handler subclass owns the wire-level ``Server``/``Date`` header
emission and the malformed-request body, and an SSL-context builder
applies the profile cipher/ALPN preferences so the TLS handshake
matches the disguise. Configuration resolution lives once in
:func:`modules.orchestrator_config.masquerade_config`.
"""

from __future__ import annotations

import logging
import os
import ssl
import threading
import time
from typing import Any

from werkzeug.serving import WSGIRequestHandler

from core.masquerade_profiles import (
    MasqueradeProfile,
    http_date,
    render_error_body,
    resolve_profile,
    server_ssl_context,
    shape_headers,
)

_CACHE_TTL_SEC = 5.0
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"at": 0.0, "config": None}

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_CERT_FILES = (
    os.path.join(_REPO_ROOT, "cert.pem"),
    os.path.join(_REPO_ROOT, "key.pem"),
)
_WERKZEUG_PAGE_MARKERS = (
    b"<!doctype html>",
    b"<html lang=en>",
)
log = logging.getLogger("lazyc2.masquerade")


def _is_werkzeug_default_page(body: bytes) -> bool:
    """Return whether a response body is werkzeug's stock error page.

    Args:
        body: Raw response body bytes.

    Returns:
        True when the body carries the exact stock signature; custom
        pages (decoy, templates) never match.
    """
    stripped = body.lstrip()[:256]
    return all(marker in stripped for marker in _WERKZEUG_PAGE_MARKERS)


def resolved_config() -> dict[str, Any]:
    """Return the masquerade config with a short-lived cache.

    Profile resolution reads the orchestrator YAML on every miss; a
    per-request read would be wasteful, so the resolved mapping is
    cached for a few seconds. Failures degrade to the disabled state so
    a config problem can never break request handling.

    Returns:
        The resolved masquerade config mapping (never ``None``).
    """
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE["config"]
        if cached is not None and (now - float(_CACHE["at"])) < _CACHE_TTL_SEC:
            return cached
    try:
        from modules.orchestrator_config import masquerade_config

        resolved = masquerade_config()
    except Exception as exc:
        log.warning("masquerade config unavailable, shield disabled: %s", exc)
        resolved = {"enabled": False, "profile": "", "proxy": {}}
    with _CACHE_LOCK:
        _CACHE["config"] = resolved
        _CACHE["at"] = time.monotonic()
    return resolved


def current_profile() -> MasqueradeProfile | None:
    """Return the active masquerade profile, or ``None`` when disabled."""
    config = resolved_config()
    if not bool(config.get("enabled", False)):
        return None
    return resolve_profile(str(config.get("profile", "")))


def apply_masquerade(app: Any) -> None:
    """Attach the response-shaping hook to a Flask application.

    Idempotent: calling twice registers the hook once. The hook never
    raises and never touches response bodies.

    Args:
        app: Flask application (monolith or factory instance).
    """
    if app.extensions.get("lazyown_masquerade"):
        return
    app.extensions["lazyown_masquerade"] = True

    @app.after_request
    def _shape_masquerade_headers(response: Any) -> Any:
        """Reshape response headers (and stock error pages) into the fake stack."""
        try:
            profile = current_profile()
            if profile is None:
                return response
            if (
                response.status_code >= 400
                and not response.direct_passthrough
                and (response.mimetype or "").lower() == "text/html"
                and _is_werkzeug_default_page(response.get_data() or b"")
            ):
                response.set_data(render_error_body(profile, response.status_code))
            shaped = shape_headers(profile, list(response.headers))
            response.headers.clear()
            for name, value in shaped:
                response.headers.add(name, value)
        except Exception:
            log.exception("masquerade response shaping failed; response left untouched")
        return response


class MasqueradeRequestHandler(WSGIRequestHandler):
    """Werkzeug request handler bound to one masquerade profile.

    Owns the wire-level ``Server``/``Date`` emission order and replaces
    the default handler error body (which would leak the real stack)
    with the profile-styled one.
    """

    _profile: MasqueradeProfile = resolve_profile("")

    def version_string(self) -> str:
        """Return the fake ``Server`` value of the bound profile."""
        return self._profile.server_header

    def date_string(self) -> str:
        """Return a locale-safe RFC 1123 date."""
        return http_date()

    def handle_one_request(self) -> None:
        """Serve one request; ignore peers that vanish mid-handshake.

        Scanners and one-shot exploit probes routinely reset a TLS
        connection before the body is written. Werkzeug logs every
        ``BrokenPipeError``/``SSLError`` as an ERROR even though the server
        stays healthy, so those disconnects are downgraded to debug noise.
        """
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError) as exc:
            log.debug("client disconnected from masqueraded listener: %s", exc)

    def _profile_headers(self) -> None:
        """Emit ``Date``/``Server`` in the profile's declared order."""
        emitted_date = False
        for token in self._profile.header_order:
            lower = str(token).lower()
            if lower == "date" and not emitted_date:
                self.send_header("Date", self.date_string())
                emitted_date = True
            elif lower == "server" and self._profile.server_header:
                self.send_header("Server", self.version_string())
        if not emitted_date:
            self.send_header("Date", self.date_string())

    def send_response(self, code: int, message: str | None = None) -> None:
        """Send the status line plus profile-ordered ``Server``/``Date``."""
        self.log_request(code)
        self.send_response_only(code, message)
        self._profile_headers()

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Answer a malformed request with the profile-styled body."""
        try:
            from core.masquerade_profiles import render_error_body

            status = int(code) if int(code) in (400, 408, 411, 414) else 400
            body = render_error_body(self._profile, status).encode("utf-8", errors="replace")
            self.send_response(status)
            self.send_header("Content-Type", self._profile.error_content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(body)
        except Exception:
            try:
                super().send_error(code, message=message, explain=explain)
            except Exception as exc:
                log.debug("masquerade send_error fallback failed for code %s: %s", code, exc)


def request_handler_class(profile: MasqueradeProfile) -> type[WSGIRequestHandler]:
    """Return a request-handler class bound to ``profile``.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.

    Returns:
        A :class:`MasqueradeRequestHandler` subclass whose instances
        present the profile, suitable for ``werkzeug.serving.make_server``.
    """
    bound = type(
        f"MasqueradeRequestHandler_{profile.name}",
        (MasqueradeRequestHandler,),
        {"_profile": profile},
    )
    return bound


def masquerade_ssl_context(certfile: str, keyfile: str, profile: MasqueradeProfile) -> ssl.SSLContext:
    """Build a server TLS context shaped by the profile.

    Thin logging wrapper over :func:`core.masquerade_profiles.server_ssl_context`
    so the C2 listener and the machine-wide proxy share one builder.

    Args:
        certfile: PEM certificate path.
        keyfile: PEM key path.

        profile: Resolved :class:`MasqueradeProfile`.

    Returns:
        A loaded :class:`ssl.SSLContext` ready for ``make_server``.

    Raises:
        Exception: Certificate loading failures propagate to the
            caller (the listener refuses to start with broken certs).
    """

    try:
        return server_ssl_context(profile, certfile, keyfile)
    except ssl.SSLError as exc:
        log.warning("masquerade cipher list rejected (%s); keeping server defaults", exc)
        return server_ssl_context(
            resolve_profile("generic"),
            certfile,
            keyfile,
        )


def listener_options(wants_tls: bool) -> dict[str, Any]:
    """Return ``make_server`` kwargs for a masqueraded listener.

    Args:
        wants_tls: Whether the listener intends to serve TLS.

    Returns:
        ``{"request_handler": <cls>, "ssl_context": <ctx>}`` with only
        the keys that override defaults; empty when the shield is
        disabled. ``ssl_context`` is present only when TLS is wanted
        and both certificate files exist, so the caller's own fallback
        stays intact otherwise.
    """
    config = resolved_config()
    if not bool(config.get("enabled", False)):
        return {}
    profile = resolve_profile(str(config.get("profile", "")))
    options: dict[str, Any] = {"request_handler": request_handler_class(profile)}
    if wants_tls and all(os.path.isfile(path) for path in _CERT_FILES):
        try:
            options["ssl_context"] = masquerade_ssl_context(_CERT_FILES[0], _CERT_FILES[1], profile)
        except Exception as exc:
            log.warning("masquerade TLS context rejected (%s); listener falls back to its own", exc)
    return options
