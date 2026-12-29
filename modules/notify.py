"""Stateless multi-channel notifier for finding events.

Ports the LAZY notify contract. Channels stay stateless so one
instance serves many configurations concurrently. Severity filters
drop noise and secret patterns are masked before dispatch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class NotifyConfig:
    """Centralized constants for notification behavior (LAZY parity)."""

    kinds: frozenset = frozenset({"dingtalk", "feishu", "wecom", "webhook", "telegram", "email"})
    events: frozenset = frozenset({"finding_created", "finding_status_changed"})
    severity_rank: tuple = ("low", "medium", "high", "critical")
    secret_patterns: tuple = (
        "sk-",
        "AKIA",
        "xoxb-",
        "ghp_",
        "xoxp-",
        "xoxa-",
        "gho_",
        "glpat-",
        "-----BEGIN",
        "password=",
        "passwd=",
    )
    digest_sec: float = 1800.0


CONFIG = NotifyConfig()

MASKED_PREFIX = "__masked__"


def masked_value(secret: str) -> str:
    """Return a masked representation keeping only a short suffix hint."""
    text = str(secret or "")
    if len(text) <= 6:
        return MASKED_PREFIX
    return MASKED_PREFIX + ":..." + text[-6:]


def is_masked(value: str) -> bool:
    """Return whether a configuration value is a masked placeholder."""
    return str(value or "").startswith(MASKED_PREFIX)


def severity_rank(severity: str, config: NotifyConfig = CONFIG) -> int:
    """Return the comparable order for a severity label."""
    try:
        return config.severity_rank.index(str(severity or "").lower()) + 1
    except ValueError:
        return 0


def mask_secrets(text: str, config: NotifyConfig = CONFIG) -> str:
    """Replace known secret prefixes with a redaction marker."""
    redacted = str(text or "")
    for marker in config.secret_patterns:
        if marker.endswith("="):
            redacted = re.sub(
                re.escape(marker) + r"[^\s&;]{1,64}", marker + "[REDACTED]", redacted, flags=re.IGNORECASE
            )
        elif marker.startswith("-----"):
            redacted = redacted.replace(marker, "[REDACTED-KEY]")
        else:
            redacted = re.sub(re.escape(marker) + r"[A-Za-z0-9_-]{4,}", "[REDACTED]", redacted)
    return _mask_url_userinfo(redacted)


def _mask_url_userinfo(text: str) -> str:
    """Replace credentials embedded in HTTP(S) URLs without backtracking."""
    lowered = text.lower()
    pieces: list[str] = []
    pos = 0
    while True:
        scheme = lowered.find("://", pos)
        if scheme < 0:
            pieces.append(text[pos:])
            return "".join(pieces)
        start = scheme + 3
        end = start
        while end < len(text) and text[end] not in "/ \t\r\n?#":
            end += 1
        authority = text[start:end]
        pieces.append(text[pos:start])
        if "@" in authority:
            pieces.append("[REDACTED]@[hidden]")
        else:
            pieces.append(authority)
        pos = end


def url_allowed(url: str) -> tuple[bool, str]:
    """SSRF dial-guard for webhook delivery (LAZY parity).

    Denies cloud metadata hosts/IPs always, denies loopback/link-local/
    private/unspecified/multicast/reserved unless
    ``LAZY_NOTIFY_ALLOW_LOCAL=1``, denies userinfo credentials in the URL,
    and resolves DNS names to catch metadata-address aliases. Redirects
    must be re-checked by the caller with this same function.

    Returns (allowed, reason).
    """
    import ipaddress as _ip
    import os as _os
    import socket as _socket
    import urllib.parse as _url

    _metadata_ips = {"169.254.169.254", "169.254.169.253", "100.100.100.200", "fd00:ec2::254"}
    _metadata_hosts = {
        "metadata.google.internal",
        "metadata.goog",
        "metadata.azure.internal",
        "instance-data",
        "instance-data-compute",
    }
    try:
        raw = str(url or "")
        parts = _url.urlparse(raw)
    except Exception:
        return False, "unparseable url"
    if parts.scheme not in ("http", "https"):
        return False, f"unsupported scheme: {parts.scheme}"
    if parts.username or parts.password or "@" in (parts.netloc or ""):
        return False, "userinfo in URL denied"
    host = (parts.hostname or "").strip().lower()
    if not host or len(host) > 253 or "\x00" in host:
        return False, "empty host"
    if host in _metadata_hosts or host in _metadata_ips:
        return False, "metadata service denied"
    if host.endswith(".metadata.google.internal"):
        return False, "metadata service denied"
    try:
        port = parts.port
    except ValueError:
        return False, "invalid port"
    if port is not None and not 1 <= port <= 65535:
        return False, "port out of range"
    allow_local = _os.environ.get("LAZY_NOTIFY_ALLOW_LOCAL", "") == "1"

    def _addr_denied(addr: _ip._BaseAddress) -> str | None:
        if str(addr).lower() in _metadata_ips or str(getattr(addr, "compressed", addr)).lower() in _metadata_ips:
            return "metadata service denied"
        if addr.is_unspecified or addr.is_multicast:
            return "restricted address denied"
        if (addr.is_loopback or addr.is_link_local or addr.is_private or addr.is_reserved) and not allow_local:
            return "loopback/link-local/private blocked (set LAZY_NOTIFY_ALLOW_LOCAL=1)"
        return None

    try:
        literal = _ip.ip_address(host.strip("[]"))
        denied = _addr_denied(literal)
        if denied:
            return False, denied
        return True, "ok"
    except ValueError:
        pass
    try:
        infos = _socket.getaddrinfo(host, None, family=_socket.AF_UNSPEC, type=_socket.SOCK_STREAM)
    except OSError:
        return True, "ok-hostname-unresolved"
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else ()
        if not sockaddr:
            continue
        ip_text = str(sockaddr[0])
        if ip_text in seen:
            continue
        seen.add(ip_text)
        try:
            resolved = _ip.ip_address(ip_text.strip("[]"))
        except ValueError:
            continue
        denied = _addr_denied(resolved)
        if denied:
            return False, denied
    return True, "ok-hostname"


def post_url_validated(url: str, data: bytes, timeout: float = 8) -> None:
    """POST data to a webhook URL after SSRF validation, guarding redirects.

    Each redirect target is re-validated with :func:`url_allowed`; a
    denied redirect aborts without following it. Raises ValueError on a
    denied URL and OSError on transport failure.
    """
    import urllib.request as _request

    ok, reason = url_allowed(url)
    if not ok:
        raise ValueError(f"webhook target denied: {reason}")

    class _GuardRedirect(_request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN202
            joined = _request.urljoin(req.full_url, newurl or "")
            allowed, why = url_allowed(joined)
            if not allowed:
                raise ValueError(f"webhook redirect denied: {why}")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = _request.build_opener(_GuardRedirect)
    post = _request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with opener.open(post, timeout=timeout):
        pass


@dataclass
class NotifyMessage:
    """Event payload awaiting channel fan-out."""

    event: str
    severity: str
    title: str
    body: str = ""
    finding_id: str = ""
    task: str = ""
    asset: str = ""


@dataclass
class Channel:
    """Single destination with its own filter and credentials."""

    kind: str
    name: str
    min_severity: str = "low"
    settings: dict = field(default_factory=dict)
    include_keywords: tuple = ()
    exclude_keywords: tuple = ()
    scope: tuple = ()
    realtime: bool = True

    def __post_init__(self) -> None:
        """Validate channel kind and event compatibility."""
        if self.kind not in CONFIG.kinds:
            raise ValueError(f"Unsupported channel kind: {self.kind}")


class Notifier:
    """Filter, render, and dispatch messages across channels."""

    def __init__(self, config: NotifyConfig = CONFIG) -> None:
        """Initialize with shared notification constants."""
        self._config = config
        self.sent: list[dict] = []
        self._digest: list[tuple] = []
        import time as _time

        self._digest_since: float = _time.time()

    def should_send(self, message: NotifyMessage, channel: Channel) -> bool:
        """Apply event, severity, keyword and scope gates (LAZY parity)."""
        if message.event not in self._config.events:
            return False
        if severity_rank(message.severity, self._config) < severity_rank(channel.min_severity, self._config):
            return False
        hay = f"{message.title}\n{message.body}".lower()
        for kw in channel.exclude_keywords or ():
            if kw and str(kw).lower() in hay:
                return False
        if channel.include_keywords:
            if not any(kw and str(kw).lower() in hay for kw in channel.include_keywords):
                return False
        if channel.scope:
            wanted = {str(s).strip().lower() for s in channel.scope if str(s).strip()}
            got = {str(message.task or "").strip().lower(), str(message.asset or "").strip().lower()} - {""}
            if wanted and not (wanted & got):
                return False
        return True

    def render(self, message: NotifyMessage) -> str:
        """Render masked Markdown text for a message."""
        title = mask_secrets(message.title, self._config)
        body = mask_secrets(message.body, self._config)
        return f"[{message.severity}] {title}\n{body}".strip()

    def dispatch(self, message: NotifyMessage, channels: list[Channel]) -> list[dict]:
        """Fan out to eligible channels and journal deliveries."""
        deliveries: list[dict] = []
        for channel in channels:
            if not self.should_send(message, channel):
                continue
            if not channel.realtime:
                self._digest.append((message, channel))
                continue
            deliveries.append({"channel": channel.name, "kind": channel.kind, "text": self.render(message)})
        self.sent.extend(deliveries)
        return deliveries

    def flush_digest(self, max_age_sec: float = 0.0) -> list[dict]:
        """Emit one digest per channel when due (default 30m, LAZY parity)."""
        import time as _time

        window = max_age_sec or self._config.digest_sec
        if _time.time() - self._digest_since < window or not self._digest:
            return []
        by_channel: dict = {}
        for message, channel in self._digest:
            by_channel.setdefault(channel.name, (channel, []))[1].append(message)
        out: list[dict] = []
        for name, (channel, messages) in by_channel.items():
            lines = [f"digest: {len(messages)} finding(s)"]
            for msg in messages[:20]:
                lines.append(f"- [{msg.severity}] {mask_secrets(msg.title, self._config)}")
            out.append({"channel": name, "kind": channel.kind, "text": "\n".join(lines)})
        self._digest.clear()
        self._digest_since = _time.time()
        self.sent.extend(out)
        return out
