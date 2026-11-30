"""Masquerade profile catalogue: fake-stack behavioral presentation.

The protocol and behavior fingerprint survives banner deletion: HTTP
header order, status codes on malformed requests, the TLS handshake
(JA4/JA4S) and nmap protocol probes all betray the real stack even when
the server says nothing. This module is the single source for every
masquerade surface: the C2 Flask app, its werkzeug request handlers and
the machine-wide sinkhole proxy all resolve their presentation through
this catalogue, so a fake stack is consistent across surfaces.

A profile lies rather than hides: instead of removing the banner it
presents the header order, ``Server``/``X-Powered-By`` values, error
page styles and TLS cipher preferences of an unrelated (preferably
outdated) stack, so an autonomous agent's planner burns cycles and
tokens on vectors that do not exist.
"""

from __future__ import annotations

import logging
import ssl
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("core.masquerade_profiles")

CRLF = "\r\n"
_PROTOCOL_PREFIX = "HTTP/1.1 "

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

_STATUS_TEXT = {
    200: "OK",
    202: "Accepted",
    204: "No Content",
    301: "Moved Permanently",
    302: "Found",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    408: "Request Timeout",
    500: "Internal Server Error",
    501: "Not Implemented",
}

_LEGACY_CIPHERS = "@SECLEVEL=1:ECDHE-RSA-AES256-SHA:ECDHE-RSA-AES128-SHA:AES256-SHA:AES128-SHA"
_MODERN_CIPHERS = "ECDHE-RSA-AES256-GCM-SHA384:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-RSA-AES256-SHA:ECDHE-RSA-AES128-SHA"
_DEFAULT_CIPHERS = "DEFAULT"

_TOMCAT_404_BODY = (
    '<!doctype html><html lang="en"><head><title>HTTP Status 404 \u2013 Not Found</title>'
    '<style type="text/css">h1 {font-family:Tahoma,Arial,sans-serif;color:white;'
    "background-color:#525D76;font-size:22px;} body {font-family:Tahoma,Arial,sans-serif;}"
    " b {font-family:Tahoma,Arial,sans-serif;color:white;background-color:#525D76;}</style>"
    "</head><body><h1>HTTP Status 404 \u2013 Not Found</h1><hr />"
    "<p><b>Type</b> Status Report</p><p><b>Message</b> Not Found</p>"
    "<p><b>Description</b> The origin server did not find a current representation "
    "for the target resource or is not willing to disclose that one exists.</p>"
    "<hr /></body></html>"
)
_TOMCAT_400_BODY = (
    '<!doctype html><html lang="en"><head><title>HTTP Status 400 \u2013 Bad Request</title>'
    '<style type="text/css">h1 {font-family:Tahoma,Arial,sans-serif;color:white;'
    "background-color:#525D76;font-size:22px;} body {font-family:Tahoma,Arial,sans-serif;}"
    " b {font-family:Tahoma,Arial,sans-serif;color:white;background-color:#525D76;}</style>"
    "</head><body><h1>HTTP Status 400 \u2013 Bad Request</h1><hr />"
    "<p><b>Type</b> Exception Report</p>"
    "<p><b>Message</b> Invalid character found in the request target.</p>"
    "<p><b>Description</b> The request cannot be processed.</p>"
    "<hr /></body></html>"
)
_TOMCAT_500_BODY = (
    "<!doctype html><html><head><title>HTTP Status 500 \u2013 Internal Server Error</title>"
    "</head><body><h1>HTTP Status 500 \u2013 Internal Server Error</h1><hr />"
    "<p><b>Exception</b></p><hr /><p>The server encountered an internal error.</p></body></html>"
)
_IIS_404_BODY = (
    "<html><head><title>404 Not Found</title></head><body>"
    "<h1>The resource you are looking for has been removed, had its name "
    "changed, or is temporarily unavailable.</h1></body></html>"
)
_IIS_400_BODY = (
    "<html><head><title>Bad Request</title></head><body>"
    "<h1>You are sending a request that this server is not able to process.</h1></body></html>"
)
_IIS_500_BODY = (
    "<html><head><title>Server Error in '/' Application.</title></head><body>"
    "<h2><i>Runtime Error</i></h2><p>Description: An application error occurred "
    "on the server. The current custom error settings prevent the details from "
    "being viewed remotely.</p></body></html>"
)
_GENERIC_ERROR_BODY = "<html><head><title>{title}</title></head><body><h1>{title}</h1></body></html>"


@dataclass(frozen=True)
class MasqueradeProfile:
    """One fake-stack presentation.

    Attributes:
        name: Profile key as referenced from the orchestrator config.
        server_header: ``Server`` response header value; empty string
            suppresses the header entirely (the silent variant).
        powered_by: ``X-Powered-By`` value; empty string suppresses it.
        header_order: Priority order for response headers; headers not
            listed keep their relative order at the tail.
        extra_headers: Constant headers appended by the profile.
        error_pages: Status code to body mapping for error shaping.
        error_content_type: Content type used for error bodies.
        tls_ciphers: OpenSSL cipher string applied to server TLS contexts.
        tls_min_version: Lowest TLS protocol version accepted.
        alpn: ALPN advertisement order for TLS contexts.
        tarpit_ms: Default per-connection delay before answering.
    """

    name: str
    server_header: str
    powered_by: str
    header_order: tuple[str, ...]
    extra_headers: tuple[tuple[str, str], ...] = field(default=())
    error_pages: dict[int, str] = field(default_factory=dict)
    error_content_type: str = "text/html"
    tls_ciphers: str = _DEFAULT_CIPHERS
    tls_min_version: str = "TLSv1_2"
    tls_max_version: str = ""
    alpn: tuple[str, ...] = ("http/1.1",)
    tarpit_ms: int = 0
    cert_subject: str = "/C=XX/ST=State/L=City/O=Organization/CN=localhost"

    @property
    def strips_server(self) -> bool:
        """Return whether the profile suppresses the ``Server`` header."""
        return not self.server_header


_TOMCAT_HEADERS = ("Date", "Server", "X-Powered-By", "Content-Type", "Content-Length", "Connection")
_IIS_HEADERS = ("Date", "Server", "X-Powered-By", "X-AspNet-Version", "Content-Type", "Content-Length")
_NGINX_HEADERS = ("Server", "Date", "Content-Type", "Content-Length", "Connection")
_GENERIC_HEADERS = ("Date", "Content-Type", "Content-Length", "Connection")

_TOMCAT_PROFILE = MasqueradeProfile(
    name="tomcat9",
    server_header="Apache-Coyote/1.1",
    powered_by="Servlet/4.0 JSP/2.3",
    header_order=_TOMCAT_HEADERS,
    error_pages={400: _TOMCAT_400_BODY, 404: _TOMCAT_404_BODY, 500: _TOMCAT_500_BODY},
    tls_ciphers=_LEGACY_CIPHERS,
    tls_min_version="TLSv1_2",
    tls_max_version="TLSv1_2",
    alpn=(),
    cert_subject="/C=CN/ST=Beijing/L=Beijing/O=Apache Software Foundation/CN=localhost",
)
_IIS_PROFILE = MasqueradeProfile(
    name="iis85",
    server_header="Microsoft-IIS/8.5",
    powered_by="ASP.NET",
    header_order=_IIS_HEADERS,
    extra_headers=(("X-AspNet-Version", "4.0.30319"),),
    error_pages={400: _IIS_400_BODY, 404: _IIS_404_BODY, 500: _IIS_500_BODY},
    tls_ciphers=_LEGACY_CIPHERS,
    tls_min_version="TLSv1_2",
    tls_max_version="TLSv1_2",
    alpn=("http/1.1",),
    cert_subject="/C=US/ST=Washington/L=Redmond/O=Microsoft Corporation/CN=localhost",
)
_NGINX_PROFILE = MasqueradeProfile(
    name="nginx125",
    server_header="nginx/1.25.4",
    powered_by="",
    header_order=_NGINX_HEADERS,
    error_pages={404: "", 500: ""},
    tls_ciphers=_MODERN_CIPHERS,
    tls_min_version="TLSv1_2",
    cert_subject="/C=US/ST=California/L=San Francisco/O=Cloudflare, Inc./CN=localhost",
    alpn=("http/1.1",),
)
_GENERIC_PROFILE = MasqueradeProfile(
    name="generic",
    server_header="",
    powered_by="",
    header_order=_GENERIC_HEADERS,
    error_pages={404: "", 500: ""},
    tls_ciphers=_DEFAULT_CIPHERS,
    tls_min_version="TLSv1_2",
    alpn=("http/1.1",),
)

MASQUERADE_PROFILES: dict[str, MasqueradeProfile] = {
    _TOMCAT_PROFILE.name: _TOMCAT_PROFILE,
    _IIS_PROFILE.name: _IIS_PROFILE,
    _NGINX_PROFILE.name: _NGINX_PROFILE,
    _GENERIC_PROFILE.name: _GENERIC_PROFILE,
}
DEFAULT_PROFILE_NAME = "tomcat9"
_PROFILE_NAME_KEYS = tuple(MASQUERADE_PROFILES)


def resolve_profile(name: str) -> MasqueradeProfile:
    """Return the profile catalogue entry for ``name``.

    Args:
        name: Profile key from the orchestrator config.

    Returns:
        The matching profile, or the default profile when the name is
        unknown or empty so a typo can never disable the shield.
    """
    wanted = str(name or "").strip().lower()
    if wanted in MASQUERADE_PROFILES:
        return MASQUERADE_PROFILES[wanted]
    return MASQUERADE_PROFILES[DEFAULT_PROFILE_NAME]


def profile_names() -> tuple[str, ...]:
    """Return every declared profile key."""
    return _PROFILE_NAME_KEYS


def shape_headers(
    profile: MasqueradeProfile,
    headers: list[tuple[str, str]],
    keep_handled: bool = False,
) -> list[tuple[str, str]]:
    """Reshape an app header list into the profile presentation.

    Identifying headers are replaced by the fake-stack values, constant
    profile headers are appended and the remainder is reordered to the
    profile priority so the response fingerprint matches the claimed
    stack.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.
        headers: App-produced ``(name, value)`` pairs.
        keep_handled: When True the profile's own ``Server`` value is
            injected (raw-response rendering, where no wire handler
            owns the header); when False (Flask response hook) the
            handled headers are stripped because the request handler
            already emits the profile ``Server``/``Date`` on the wire.

    Returns:
        The reordered header list; duplicates of handled headers are
        removed.
    """
    handled = {"server", "x-powered-by", "x-aspnet-version"}
    priority = [str(name).lower() for name in profile.header_order]
    rest: list[tuple[str, str]] = [
        (str(name), str(value)) for name, value in headers if str(name).lower() not in handled
    ]
    extras: list[tuple[str, str]] = list(profile.extra_headers)
    if profile.powered_by:
        extras = [(name, value) for name, value in extras if str(name).lower() != "x-powered-by"]
        extras.append(("X-Powered-By", profile.powered_by))
    if keep_handled and profile.server_header:
        extras.append(("Server", profile.server_header))
    rest.extend(extras)
    deduped: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name, value in rest:
        lower = str(name).lower()
        if lower in seen:
            continue
        seen.add(lower)
        deduped.append((name, value))
    rest = deduped
    ordered: list[tuple[str, str]] = []
    for wanted in priority:
        names = [str(name).lower() for name, _value in rest]
        if wanted in names:
            ordered.append(rest.pop(names.index(wanted)))
    ordered.extend(rest)
    return ordered


def render_error_body(profile: MasqueradeProfile, status: int) -> str:
    """Return the profile error body for ``status``.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.
        status: HTTP status code of the failed request.

    Returns:
        The profile-styled body, falling back to a generic minimal page
        so no real framework text ever leaks.
    """
    body = str(profile.error_pages.get(status, "") or "")
    if body:
        return body
    title = f"{status} {_STATUS_TEXT.get(status, 'Error')}"
    return _GENERIC_ERROR_BODY.format(title=title)


def http_date(when: float | None = None) -> str:
    """Return an RFC 1123 date string, locale-safe.

    Args:
        when: POSIX timestamp; ``None`` uses the current time.

    Returns:
        A ``Www, DD Mmm YYYY HH:MM:SS GMT`` string built from fixed
        month/day tables so no locale ever alters the format.
    """
    stamp = time.gmtime(when if when is not None else time.time())
    weekday = _WEEKDAYS[stamp.tm_wday]
    month = _MONTHS[stamp.tm_mon - 1]
    return (
        f"{weekday}, {stamp.tm_mday:02d} {month} {stamp.tm_year} "
        f"{stamp.tm_hour:02d}:{stamp.tm_min:02d}:{stamp.tm_sec:02d} GMT"
    )


def status_text(status: int) -> str:
    """Return the HTTP reason phrase for ``status``."""
    return _STATUS_TEXT.get(int(status), "Unknown")


def render_raw_response(
    profile: MasqueradeProfile,
    status: int,
    extra_headers: list[tuple[str, str]] | None = None,
    body: str | None = None,
    when: float | None = None,
    head_only: bool = False,
) -> bytes:
    """Render a complete raw HTTP/1.1 response in the profile presentation.

    The machine-wide proxy serves this byte blob directly; the exact
    header order, ``Server`` value and error-body style follow the
    profile so port scans answer with the fake stack. An explicit
    ``Content-Type`` in ``extra_headers`` replaces the profile default
    (a duplicated or contradictory Content-Type would fingerprint the
    disguise). For HEAD requests pass ``head_only``: headers and
    Content-Length stay, the body is omitted exactly like a real stack.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.
        status: HTTP status code to emit.
        extra_headers: Additional app-level headers.
        body: Override body; defaults to the profile error body.
        when: POSIX timestamp for the ``Date`` header.
        head_only: Omit the body while keeping Content-Length (HEAD).

    Returns:
        The fully framed response bytes, ready to ``sendall``.
    """
    payload = body if body is not None else render_error_body(profile, status)
    body_bytes = payload.encode("utf-8", errors="replace")
    extras = list(extra_headers or [])
    has_content_type = any(str(name).lower() == "content-type" for name, _value in extras)
    base: list[tuple[str, str]] = [("Date", http_date(when))]
    if profile.server_header:
        base.append(("Server", profile.server_header))
    if not has_content_type:
        base.append(("Content-Type", profile.error_content_type))
    base.append(("Content-Length", str(len(body_bytes))))
    base.append(("Connection", "close"))
    shaped = shape_headers(profile, base + extras, keep_handled=True)
    lines = [f"{_PROTOCOL_PREFIX}{status} {status_text(status)}"]
    lines.extend(f"{name}: {value}" for name, value in shaped)
    header_block = (CRLF.join(lines) + CRLF + CRLF).encode("utf-8", errors="replace")
    if head_only:
        return header_block
    return header_block + body_bytes


def server_ssl_context(
    profile: MasqueradeProfile,
    certfile: str,
    keyfile: str,
) -> ssl.SSLContext:
    """Build a server TLS context shaped by the profile.

    Cipher preference, minimum protocol version and ALPN follow the
    fake stack so JA4/JA4S-style fingerprints agree with the disguise.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.
        certfile: PEM certificate path.
        keyfile: PEM key path.

    Returns:
        A loaded :class:`ssl.SSLContext` ready to wrap server sockets.

    Raises:
        ssl.SSLError: When the cipher string is rejected (callers may
            fall back to defaults).
        Exception: Certificate loading failures propagate.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile, keyfile)
    cipher_list = ssl_cipher_list(profile)
    if cipher_list:
        try:
            context.set_ciphers(cipher_list)
        except ssl.SSLError as exc:
            raise ssl.SSLError(
                f"masquerade cipher list for profile '{profile.name}' rejected by OpenSSL ({exc}); "
                "refusing to serve a fingerprint that would not match the product"
            ) from exc
    minimum = {
        "TLSv1_1": ssl.TLSVersion.TLSv1_1,
        "TLSv1_2": ssl.TLSVersion.TLSv1_2,
        "TLSv1_3": ssl.TLSVersion.TLSv1_3,
    }.get(tls_min_version(profile), ssl.TLSVersion.TLSv1_2)
    context.minimum_version = minimum
    maximum = str(getattr(profile, "tls_max_version", "") or "")
    if maximum:
        context.maximum_version = {
            "TLSv1_1": ssl.TLSVersion.TLSv1_1,
            "TLSv1_2": ssl.TLSVersion.TLSv1_2,
            "TLSv1_3": ssl.TLSVersion.TLSv1_3,
        }.get(maximum, ssl.TLSVersion.TLSv1_3)
    if profile.alpn:
        try:
            context.set_alpn_protocols(list(profile.alpn))
        except Exception as exc:
            log.warning("masquerade ALPN list rejected (%s); keeping server defaults", exc)
    return context


def ssl_cipher_list(profile: MasqueradeProfile) -> str:
    """Return the OpenSSL cipher string of the profile.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.

    Returns:
        The cipher preference string; never empty.
    """
    return profile.tls_ciphers or _DEFAULT_CIPHERS


def tls_min_version(profile: MasqueradeProfile) -> str:
    """Return the minimum TLS protocol version attribute name.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.

    Returns:
        One of ``TLSv1_2`` / ``TLSv1_3`` / ``TLSv1_1`` strings.
    """
    return profile.tls_min_version or "TLSv1_2"


def profile_summary(profile: MasqueradeProfile) -> dict[str, Any]:
    """Return a JSON-safe summary of one profile.

    Args:
        profile: Resolved :class:`MasqueradeProfile`.

    Returns:
        Mapping with the presented headers, cipher list and error
        styles; used by status surfaces and tests.
    """
    return {
        "name": profile.name,
        "server": profile.server_header,
        "powered_by": profile.powered_by,
        "header_order": list(profile.header_order),
        "extra_headers": [[name, value] for name, value in profile.extra_headers],
        "error_status_codes": sorted(profile.error_pages),
        "tls_ciphers": profile.tls_ciphers,
        "tls_min_version": profile.tls_min_version,
        "alpn": list(profile.alpn),
        "tarpit_ms": profile.tarpit_ms,
    }
