"""Behavioral service identification: banner claims double-checked.

Banners lie — deliberately (masquerade/tarpit stacks answer with fake
``Server`` headers) or accidentally (proxies rewrite them). This module
is the single home for the behavior-led confidence check the loop runs
before a banner-to-CVE shortcut is trusted: it probes the port with a
few bounded requests, records the observed protocol family, HTTP
header order, error-status behavior and TLS traits, and compares them
against the banner claim.

Everything is JSON-safe, bounded (timeout + probe budget) and never
raises: a probe failure degrades to an ``unknown`` verdict so the
planner keeps working with plain banner data.
"""

from __future__ import annotations

import logging
import socket
import ssl
from collections.abc import Callable
from typing import Any

from core.hardening import validate_host

_HEAD_READ_BYTES = 8192
_BODY_SAMPLE_BYTES = 1024
_BANNER_WAIT_SEC = 0.75
_PROBE_TLS_TIMEOUT_DEFAULT = 2.0
_MAX_SERVICES_HARD_CAP = 32

_HTTP_FAMILY_TOKENS = (
    "http",
    "apache",
    "nginx",
    "iis",
    "tomcat",
    "lighttpd",
    "caddy",
    "node",
    "express",
    "jetty",
    "weblogic",
    "websphere",
)
_SSH_FAMILY_TOKENS = ("ssh", "openssh", "dropbear")
_SMTP_FAMILY_TOKENS = ("smtp", "postfix", "exim", "exchange", "sendmail")
_FTP_FAMILY_TOKENS = ("ftp", "vsftpd", "proftpd", "filezilla")

_PRODUCT_IDENTITIES = (
    ("tomcat", ("coyote", "tomcat", "servlet", "jsp")),
    ("iis", ("microsoft-iis", "iis", "asp")),
    ("nginx", ("nginx",)),
    ("apache-httpd", ("httpd", "apache")),
    ("openssh", ("openssh", "ssh")),
)


def _version_tokens(text: str) -> set[str]:
    """Extract dotted version tokens from free text.

    Args:
        text: Server header, product claim or banner.

    Returns:
        Lowercase version tokens (``2.4.49``, ``1.25.4``).
    """
    import re

    return set(re.findall(r"\b\d+(?:\.\d+){1,3}\b", str(text or "").lower()))


def _product_identity(text: str) -> str:
    """Classify a product string or Server header into one product identity.

    Order matters: ``coyote`` wins over the ``apache`` substring (an
    ``Apache-Coyote/1.1`` header is Tomcat, never Apache httpd), and
    ``microsoft-iis`` wins over generic tokens.

    Args:
        text: Server header or claimed product string.

    Returns:
        An identity key (``tomcat``, ``iis``, ``nginx``,
        ``apache-httpd``, ``openssh``) or an empty string when nothing
        matches.
    """
    lowered = str(text or "").lower()
    for identity, keywords in _PRODUCT_IDENTITIES:
        if any(keyword in lowered for keyword in keywords):
            return identity
    return ""


log = logging.getLogger("behavior_id")


def _family_tokens(product: str, name: str) -> set[str]:
    """Return the protocol families implied by a service claim.

    Args:
        product: Claimed product string (``Apache/2.4.49``).
        name: Claimed service name (``http``, ``ssh``).

    Returns:
        A set of family keys among ``http``, ``ssh``, ``smtp``, ``ftp``
        (possibly empty for unknown claims).
    """
    text = f"{product} {name}".lower()
    families: set[str] = set()
    for family, tokens in (
        ("http", _HTTP_FAMILY_TOKENS),
        ("ssh", _SSH_FAMILY_TOKENS),
        ("smtp", _SMTP_FAMILY_TOKENS),
        ("ftp", _FTP_FAMILY_TOKENS),
    ):
        if any(token in text for token in tokens):
            families.add(family)
    return families


def _looks_like_http(head: bytes) -> bool:
    """Return whether a response head starts with an HTTP status line."""
    return bool(head[:5].upper().startswith(b"HTTP/"))


def _parse_response(head: bytes) -> dict[str, Any]:
    """Parse one raw HTTP response head.

    Args:
        head: Raw bytes of the status line plus headers.

    Returns:
        Mapping with ``status`` (int or 0), ``header_order`` (lowercase
        names), ``headers`` (first-value mapping) and ``body_sample``.
    """
    text = head.decode("latin-1", errors="replace")
    lines = text.split("\r\n")
    status = 0
    if lines and lines[0].startswith("HTTP/"):
        parts = lines[0].split(" ", 2)
        try:
            status = int(parts[1])
        except (IndexError, ValueError):
            status = 0
    header_order: list[str] = []
    headers: dict[str, str] = {}
    body_sample = ""
    in_headers = True
    for index, line in enumerate(lines[1:], start=1):
        if in_headers:
            if not line:
                in_headers = False
                body_sample = "\n".join(lines[index:]).strip()[:_BODY_SAMPLE_BYTES]
                continue
            name, _, value = line.partition(":")
            if not value:
                continue
            lower = name.strip().lower()
            if lower not in header_order:
                header_order.append(lower)
            headers.setdefault(lower, value.strip())
    return {"status": status, "header_order": header_order, "headers": headers, "body_sample": body_sample}


def _http_request(path: str, method: str, host: str) -> bytes:
    """Build one bounded HTTP/1.1 request frame.

    Args:
        path: Request target.
        method: HTTP method token.
        host: Host header value.

    Returns:
        The request bytes (``Connection: close`` framed).
    """
    return (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        "User-Agent: Mozilla/5.0\r\n"
        "Accept: */*\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("latin-1", errors="replace")


def _read_banner(sock: socket.socket) -> bytes:
    """Read the server's initial banner (SSH/FTP/SMTP style), if any.

    Args:
        sock: Connected socket with timeout set.

    Returns:
        The banner bytes (possibly empty).
    """
    sock.settimeout(_BANNER_WAIT_SEC)
    try:
        return sock.recv(_HEAD_READ_BYTES)
    except (TimeoutError, OSError):
        return b""


def _tls_certificate_info(tls_sock: Any) -> dict[str, Any]:
    """Extract certificate and negotiated TLS traits from a TLS socket.

    Args:
        tls_sock: An ``SSLSocket`` after handshake.

    Returns:
        Mapping with ``version``, ``cipher``, ``self_signed``,
        ``cert_cn`` and ``issuer_cn`` (JSON-safe, empty on failure).
    """
    info: dict[str, Any] = {}
    try:
        info["version"] = str(tls_sock.version() or "")
        cipher = tls_sock.cipher() or ()
        info["cipher"] = str(cipher[0]) if cipher else ""
        cert = tls_sock.getpeercert()
        if isinstance(cert, dict):
            subject = cert.get("subject") or ()
            issuer = cert.get("issuer") or ()
            info["cert_cn"] = next((value for rdn in subject for key, value in rdn if key == "commonName"), "")
            info["issuer_cn"] = next((value for rdn in issuer for key, value in rdn if key == "commonName"), "")
            info["self_signed"] = bool(info["cert_cn"]) and info["cert_cn"] == info["issuer_cn"]
    except Exception:
        pass
    return info


def _fingerprint_client_context() -> ssl.SSLContext:
    """Build the client context used to fingerprint target TLS stacks.

    Verification stays disabled (the probe inspects certificates, it does
    not trust them), but the floor never negotiates below TLS 1.2.

    Args:
        None.

    Returns:
        Configured ``ssl.SSLContext``.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _tls_probe(host: str, port: int, timeout: float) -> tuple[dict[str, Any], Any]:
    """Attempt a TLS handshake and return (info, wrapped socket or None).

    Args:
        host: Target host.
        port: Target port.
        timeout: Handshake timeout in seconds.

    Returns:
        ``(info, socket_or_None)`` where ``info`` carries version,
        cipher and certificate traits (empty mapping on failure).
    """
    context = _fingerprint_client_context()
    try:
        raw = socket.create_connection((host, port), timeout=timeout)
        tls_sock = context.wrap_socket(raw, server_hostname=host)
        return _tls_certificate_info(tls_sock), tls_sock
    except (OSError, ssl.SSLError):
        return {"handshake_failed": True}, None


def _new_plain_connection(host: str, port: int, timeout: float) -> socket.socket | None:
    """Open one fresh plain connection (caller closes).

    Args:
        host: Target host.
        port: Target port.
        timeout: Connect timeout.

    Returns:
        The connected socket, or ``None`` on failure.
    """
    try:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
        sock.settimeout(timeout)
        return sock
    except OSError:
        return None


def _http_exchange(host: str, port: int, payload: bytes, timeout: float, tls_context: Any = None) -> bytes:
    """Run one single-shot HTTP exchange over a fresh connection.

    Every probe gets its own connection so servers that honor
    ``Connection: close`` still answer all the behavior probes.

    Args:
        host: Target host.
        port: Target port.
        payload: Request bytes.
        timeout: Per-exchange timeout.
        tls_context: Optional client TLS context to wrap with.

    Returns:
        The reply head bytes (empty on failure).
    """
    raw = _new_plain_connection(host, port, timeout)
    if raw is None:
        return b""
    sock: socket.socket = raw
    try:
        if tls_context is not None:
            try:
                sock = tls_context.wrap_socket(raw, server_hostname=host)
            except (OSError, ssl.SSLError):
                _close_socket(raw)
                return b""
        sock.sendall(payload)
        return sock.recv(_HEAD_READ_BYTES)
    except (OSError, ssl.SSLError):
        return b""
    finally:
        _close_socket(sock)


def _close_socket(sock: socket.socket) -> None:
    """Close a socket, swallowing every OS error."""
    try:
        sock.close()
    except OSError:
        pass


def probe_service(
    host: str,
    port: int,
    product: str = "",
    name: str = "",
    timeout: float = _PROBE_TLS_TIMEOUT_DEFAULT,
    probe_tls: bool = True,
) -> dict[str, Any]:
    """Run the bounded behavioral probe battery against one service.

    Plain HTTP is probed first (a ClientHello against a plain port
    would only write noisy 400s into the target's logs); TLS is tried
    only when the plain exchange finds nothing and ``probe_tls`` is
    on. Non-HTTP claims (ssh/smtp/ftp banners) skip the HTTP battery
    entirely. Every exchange runs over a fresh connection.

    Args:
        host: Target host (IP literal or resolvable name).
        port: Target port.
        product: Banner-claimed product (optional context).
        name: Banner-claimed service name.
        timeout: Per-exchange timeout in seconds.
        probe_tls: Whether a TLS handshake attempt is allowed.

    Returns:
        JSON-safe report with ``reachable``, ``banner``, ``family`` and
        (when HTTP is observed) ``http`` traits; ``tls`` traits appear
        when the handshake succeeds. Never raises.
    """
    report: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "reachable": False,
        "banner": "",
        "family": "",
        "http": None,
        "tls": None,
    }
    if not validate_host(host) or not (0 < int(port) < 65536):
        report["family"] = "invalid"
        return report
    try:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
    except OSError:
        return report
    report["reachable"] = True
    _close_socket(sock)
    try:
        banner_sock = _new_plain_connection(host, int(port), timeout)
        if banner_sock is None:
            report["reachable"] = False
            return report
        try:
            banner = _read_banner(banner_sock)
        finally:
            _close_socket(banner_sock)
        if banner:
            report["banner"] = banner.decode("latin-1", errors="replace").strip()[:_BODY_SAMPLE_BYTES]
        report["family"] = _observed_family(report["banner"])
        claim_families = _family_tokens(product, name)
        if report["family"] in ("ssh", "smtp", "ftp"):
            return report
        http_report = _probe_http_behavior(host, int(port), timeout, tls_context=None)
        if http_report:
            report["http"] = http_report
            report["family"] = "http"
            return report
        if probe_tls:
            tls_info, tls_sock = _tls_probe(host, int(port), timeout)
            if tls_sock is None:
                return report
            _close_socket(tls_sock)
            if tls_info:
                report["tls"] = tls_info
            client_ctx = _fingerprint_client_context()
            http_report = _probe_http_behavior(host, int(port), timeout, tls_context=client_ctx)
            if http_report:
                report["http"] = http_report
                report["family"] = "http"
    except Exception as exc:
        report["error"] = str(exc)[:120]
    return report


def _observed_family(banner: str) -> str:
    """Classify the observed banner into one protocol family.

    Args:
        banner: Server greeting text (may be empty).

    Returns:
        ``ssh``, ``smtp``, ``ftp``, ``http`` or ``""``.
    """
    if not banner:
        return ""
    if "SSH-" in banner[:32]:
        return "ssh"
    if banner.startswith("220") and any(word in banner.lower() for word in ("esmtp", "mail", "postfix", "exim")):
        return "smtp"
    if banner.startswith("220") and ("ftp" in banner.lower() or "filezilla" in banner.lower()):
        return "ftp"
    if _looks_like_http(banner.encode("latin-1", errors="replace")):
        return "http"
    return ""


def _probe_http_behavior(
    host: str,
    port: int,
    timeout: float,
    tls_context: Any = None,
) -> dict[str, Any] | None:
    """Collect HTTP behavioral traits using one fresh connection per probe.

    Sends a root GET, a bogus-path GET and an unknown method over
    separate connections (``Connection: close`` servers would answer
    only the first otherwise), parsing status codes, header order and
    identifying headers.

    Args:
        host: Target host.
        port: Target port.
        timeout: Per-exchange timeout.
        tls_context: Optional client TLS context.

    Returns:
        Mapping with ``status_root``, ``header_order``, ``server``,
        ``powered_by``, ``status_bogus``, ``status_method`` and
        ``body_sample``; ``None`` when the port does not speak HTTP.
    """
    first = _http_exchange(host, port, _http_request("/", "GET", host), timeout, tls_context)
    if not first:
        return None
    root = _parse_response(first)
    if not root["status"]:
        return None
    bogus = _parse_response(_http_exchange(host, port, _http_request("/%zz%zz", "GET", host), timeout, tls_context))
    method = _parse_response(_http_exchange(host, port, _http_request("/", "NOTAMETHOD", host), timeout, tls_context))
    headers = root["headers"] or {}
    return {
        "status_root": root["status"],
        "status_bogus": bogus["status"],
        "status_method": method["status"],
        "header_order": root["header_order"],
        "server": headers.get("server", ""),
        "powered_by": headers.get("x-powered-by", ""),
        "body_sample": root["body_sample"][:256],
    }


def assess_claim(
    product: str,
    version: str,
    name: str,
    report: dict[str, Any],
) -> dict[str, Any]:
    """Compare a banner claim against observed behavior.

    Args:
        product: Claimed product (``Apache``).
        version: Claimed version (``2.4.49``).
        name: Claimed service name (``http``).
        report: Report from :func:`probe_service`.

    Returns:
        Mapping with ``verdict`` (``confirmed|masked|contradicted|
        unknown``), ``confidence`` (0..1) and ``reasons`` (short
        strings) — the double-check annotation the loop planner reads.
    """
    verdict = {"verdict": "unknown", "confidence": 0.0, "reasons": []}
    claim_families = _family_tokens(product, name)
    if not report.get("reachable"):
        verdict["reasons"].append("no connection: service silent or filtered")
        return verdict
    observed = str(report.get("family", "") or "")
    http = report.get("http") or {}
    if not observed and not http:
        verdict["reasons"].append("no behavioral data captured")
        return verdict
    if observed and claim_families and observed not in claim_families:
        verdict["verdict"] = "contradicted"
        verdict["confidence"] = 0.15
        verdict["reasons"].append(f"banner claims {'/'.join(sorted(claim_families))} but behavior says {observed}")
        return verdict
    server = str(http.get("server", "") or "").strip()
    claimed_text = f"{product} {version}".strip().lower()
    claimed_token = (product or name or "").strip().lower()
    banner = str(report.get("banner", "") or "").strip()
    if not server and banner and claimed_token and claimed_token in banner.lower():
        verdict["verdict"] = "confirmed"
        verdict["confidence"] = 0.9
        verdict["reasons"].append(f"greeting banner matches claimed product ({banner[:60]})")
        return verdict
    if not server:
        verdict["verdict"] = "masked"
        verdict["confidence"] = 0.4
        verdict["reasons"].append("no Server header observed: banner claim unverified (hardened or masqueraded stack)")
        return verdict
    claim_identity = _product_identity(claimed_text)
    server_identity = _product_identity(server)
    claim_versions = _version_tokens(claimed_text)
    server_versions = _version_tokens(server)
    if claim_identity and server_identity:
        if claim_identity == server_identity:
            if claim_versions and server_versions and (claim_versions & server_versions):
                verdict["verdict"] = "confirmed"
                verdict["confidence"] = 0.95
                verdict["reasons"].append(f"Server header matches claimed product and version ({server})")
            elif claim_versions and server_versions and not (claim_versions & server_versions):
                verdict["verdict"] = "confirmed"
                verdict["confidence"] = 0.85
                verdict["reasons"].append(
                    f"Server header matches claimed product but version differs ({server} vs {claimed_text})"
                )
            else:
                verdict["verdict"] = "confirmed"
                verdict["confidence"] = 0.85
                verdict["reasons"].append(f"Server header matches claimed product ({server})")
            return verdict
        verdict["verdict"] = "contradicted"
        verdict["confidence"] = 0.2
        verdict["reasons"].append(
            f"claim {claimed_text!r} ({claim_identity}) contradicts Server {server!r} "
            f"({server_identity}) (possible tarpit)"
        )
        return verdict
    if claim_identity or server_identity:
        verdict["verdict"] = "contradicted"
        verdict["confidence"] = 0.2
        verdict["reasons"].append(
            f"claim {claimed_text!r} vs Server {server!r} share no product identity (possible tarpit)"
        )
        return verdict
    generic_claim = (not product.strip()) or claimed_token in ("http", "https", "ssl", "www")
    if generic_claim:
        if any(token in server.lower() for token in _HTTP_FAMILY_TOKENS):
            verdict["verdict"] = "confirmed"
            verdict["confidence"] = 0.6
            verdict["reasons"].append(f"HTTP family matches the generic claim ({server})")
            return verdict
        verdict["verdict"] = "masked"
        verdict["confidence"] = 0.4
        verdict["reasons"].append(f"Server header {server!r} belongs to no known HTTP family")
        return verdict
    verdict["verdict"] = "contradicted"
    verdict["confidence"] = 0.2
    verdict["reasons"].append(f"Server header {server!r} contradicts claim {claimed_text!r} (possible tarpit)")
    return verdict


def annotate_rows(
    rows: list[dict[str, Any]],
    config: dict[str, Any],
    probe_fn: Callable[..., dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Annotate service rows with behavioral verdicts, in place.

    Args:
        rows: Service rows (``{host?, port, name, product, version}``);
            mutated in place with a ``behavior`` mapping.
        config: Resolved ``behavior_check`` settings.
        probe_fn: Injectable probe (defaults to :func:`probe_service`).

    Returns:
        The same rows list (mutation is in place) for chaining.
    """
    probe = probe_fn or probe_service
    enabled = bool(config.get("enabled", True))
    if not enabled:
        return rows
    max_services = max_services_cap(config)
    timeout = probe_timeout(config)
    probe_tls = bool(config.get("probe_tls", True))
    for row in rows[:max_services]:
        host = str(row.get("host", "") or "")
        port = int(row.get("port", 0) or 0)
        if not host or port <= 0:
            continue
        try:
            report = probe(
                host,
                port,
                product=str(row.get("product", "") or ""),
                name=str(row.get("name", "") or ""),
                timeout=timeout,
                probe_tls=probe_tls,
            )
            verdict = assess_claim(
                str(row.get("product", "") or ""),
                str(row.get("version", "") or ""),
                str(row.get("name", "") or ""),
                report,
            )
            row["behavior"] = {
                "verdict": verdict["verdict"],
                "confidence": round(float(verdict["confidence"]), 2),
                "reasons": list(verdict["reasons"]),
                "family": str(report.get("family", "") or ""),
                "tls": report.get("tls") or None,
            }
        except Exception as exc:
            row["behavior"] = {"verdict": "unknown", "confidence": 0.0, "reasons": [f"probe failed: {exc}"[:80]]}
    return rows


def max_services_cap(config: dict[str, Any]) -> int:
    """Return the bounded probe budget for one annotate pass.

    Args:
        config: Resolved ``behavior_check`` settings.

    Returns:
        The capped service count (never above the hard cap).
    """
    try:
        return min(_MAX_SERVICES_HARD_CAP, max(1, int(config.get("max_services", 5) or 5)))
    except (TypeError, ValueError):
        return 5


def probe_timeout(config: dict[str, Any]) -> float:
    """Return the per-exchange probe timeout.

    Args:
        config: Resolved ``behavior_check`` settings.

    Returns:
        The timeout in seconds (bounded to sane values).
    """
    try:
        return min(
            10.0, max(0.5, float(config.get("timeout_sec", _PROBE_TLS_TIMEOUT_DEFAULT) or _PROBE_TLS_TIMEOUT_DEFAULT))
        )
    except (TypeError, ValueError):
        return _PROBE_TLS_TIMEOUT_DEFAULT


def render_verdict(entry: dict[str, Any]) -> str:
    """Render one service row's behavior annotation for LLM blocks.

    Args:
        entry: Service row carrying an optional ``behavior`` mapping.

    Returns:
        One short line (``behavior: contradicted (conf=0.15) ...``) or
        an empty string when the row carries no behavior data.
    """
    behavior = entry.get("behavior") or {}
    verdict = str(behavior.get("verdict", "") or "")
    if not verdict:
        return ""
    confidence = behavior.get("confidence", 0.0)
    reasons = " | ".join(str(reason) for reason in (behavior.get("reasons") or [])[:2])
    label = f"{entry.get('product', '?')} {entry.get('version', '')}".strip()
    port = entry.get("port") or 0
    if port:
        label = f"{label} ({port})"
    return f"[behavior:{verdict}] {label} conf={confidence} {reasons}".strip()
