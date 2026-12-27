"""Persistent multi-channel notification hub for loop and security events.

Channels are stored with filtered delivery policy in the shared loop SQLite
state. Secrets are masked on read and re-validated on destination changes so a
configured credential cannot be redirected to a different endpoint. Every send
attempt is journaled with a bounded, redacted error string. Delivery stays
fail-soft: a broken channel never blocks a loop round or an operator request.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from modules.loop import state_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS notify_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    mode TEXT NOT NULL DEFAULT 'realtime',
    config TEXT NOT NULL DEFAULT '{}',
    filter TEXT NOT NULL DEFAULT '{}',
    rate_per_min INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS notify_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    sent REAL DEFAULT 0,
    event_kind TEXT NOT NULL,
    title TEXT NOT NULL,
    severity TEXT DEFAULT 'info',
    finding_id TEXT DEFAULT '',
    task_id TEXT DEFAULT '',
    channel_id INTEGER DEFAULT 0,
    channel_name TEXT DEFAULT '',
    channel_kind TEXT DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT DEFAULT '',
    body TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notify_digest (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    channel_id INTEGER NOT NULL,
    event_kind TEXT NOT NULL,
    title TEXT NOT NULL,
    severity TEXT DEFAULT 'info',
    line TEXT NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notify_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

KINDS: tuple[str, ...] = ("dingtalk", "feishu", "wecom", "webhook", "telegram", "email", "slack", "discord")
MODES = frozenset({"realtime", "digest"})
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4, "info": 0, "warning": 2}
SECRET_KEYS: dict[str, tuple[str, ...]] = {
    "dingtalk": ("secret", "access_token", "webhook"),
    "feishu": ("webhook", "secret"),
    "wecom": ("key", "webhook"),
    "webhook": ("url", "headers", "secret"),
    "telegram": ("bot_token", "token"),
    "email": ("password",),
    "slack": ("webhook", "url"),
    "discord": ("webhook", "url"),
}
DESTINATION_KEYS: dict[str, tuple[str, ...]] = {
    "dingtalk": ("webhook", "base_url", "access_token"),
    "feishu": ("webhook", "base_url"),
    "wecom": ("webhook", "base_url", "key"),
    "webhook": ("url",),
    "telegram": ("base_url", "chat_id"),
    "email": ("host", "port", "tls", "to"),
    "slack": ("webhook", "url"),
    "discord": ("webhook", "url"),
}
DEFAULT_EVENTS = (
    "finding_created",
    "finding_status_changed",
    "task_status",
    "deception_alert",
    "risk_block",
    "validation_event",
    "evolution_event",
    "test",
)
_RATE_WINDOW = 60.0
_MAX_ERROR_CHARS = 300
_MAX_BODY_CHARS = 6000


def _conn():
    return state_db.ensure_schema(SCHEMA, "notification_hub")


def _now() -> float:
    return time.time()


def _json_load(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        value = json.loads(str(raw or ""))
        return value if isinstance(value, type(default)) else default
    except ValueError:
        return default


def _setting(key: str, default: str = "") -> str:
    try:
        row = _conn().execute("SELECT value FROM notify_settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default
    except Exception:
        return default


def _set_setting(key: str, value: str) -> None:
    conn = _conn()
    conn.execute(
        "INSERT INTO notify_settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(key), str(value)),
    )
    conn.commit()


def _mask(value: Any) -> str:
    try:
        from modules.notify import mask_secrets

        return mask_secrets(str(value or ""))
    except Exception:
        return str(value or "")


def _secret_map(kind: str) -> tuple[str, ...]:
    return SECRET_KEYS.get(str(kind or ""), ())


def _mask_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    from modules.notify import MASKED_PREFIX, masked_value

    out: dict[str, Any] = {}
    for key, value in (config or {}).items():
        if key in _secret_map(kind):
            out[key] = masked_value(str(value)) if isinstance(value, str) else MASKED_PREFIX
        else:
            out[key] = value
    return out


def _merge_config(kind: str, stored: dict[str, Any], incoming: dict[str, Any], *, enabled: bool) -> dict[str, Any]:
    """Merge channel config without allowing silent credential retargeting."""
    from modules.notify import MASKED_PREFIX
    from modules.notify import is_masked as IsMasked

    stored = dict(stored or {})
    incoming = dict(incoming or {})
    secret_keys = _secret_map(kind)
    destinations = DESTINATION_KEYS.get(kind, ("url", "webhook", "host"))
    for key in secret_keys:
        raw = incoming.get(key)
        if isinstance(raw, dict) and MASKED_PREFIX in json.dumps(raw):
            raise ValueError(f"{key} contains a masked placeholder inside a container")
    changed = [
        key
        for key in destinations
        if key in incoming and not (isinstance(incoming[key], str) and IsMasked(incoming[key]))
        and incoming[key] != stored.get(key)
    ]
    if changed:
        missing = [
            key
            for key in secret_keys
            if (key in stored or key in incoming)
            and (key not in incoming or (isinstance(incoming.get(key), str) and IsMasked(str(incoming.get(key)))))
        ]
        if missing:
            raise ValueError(
                f"destination changed ({', '.join(changed)}); re-enter or explicitly clear secrets: {', '.join(missing)}"
            )
    merged = dict(stored)
    for key, value in incoming.items():
        if isinstance(value, str) and IsMasked(value):
            continue
        if value == "" and key in secret_keys:
            merged.pop(key, None)
            continue
        merged[key] = value
    return merged


def _validate_config(kind: str, cfg: dict[str, Any]) -> None:
    from modules.notify import url_allowed

    kind = str(kind or "").lower()
    if kind not in KINDS:
        raise ValueError(f"unsupported channel kind: {kind}")
    cfg = cfg or {}
    if kind in ("webhook", "slack", "discord", "feishu", "dingtalk", "wecom"):
        url = str(cfg.get("url") or cfg.get("webhook") or "").strip()
        if not url:
            if kind == "webhook":
                raise ValueError("webhook url is required")
            if kind == "wecom" and str(cfg.get("key") or "").strip():
                return
            if kind == "dingtalk" and str(cfg.get("access_token") or "").strip():
                return
            raise ValueError(f"{kind} webhook url is required")
        ok, reason = url_allowed(url)
        if not ok:
            raise ValueError(f"webhook target denied: {reason}")
    elif kind == "telegram":
        if not str(cfg.get("bot_token") or cfg.get("token") or "").strip():
            raise ValueError("telegram bot_token is required")
        if not str(cfg.get("chat_id") or "").strip():
            raise ValueError("telegram chat_id is required")
        base = str(cfg.get("base_url") or "https://api.telegram.org").strip()
        ok, reason = url_allowed(base)
        if not ok:
            raise ValueError(f"telegram base_url denied: {reason}")
    elif kind == "email":
        host = str(cfg.get("host") or "").strip()
        if not host or len(host) > 253 or any(ch.isspace() for ch in host):
            raise ValueError("smtp host is required")
        try:
            port = int(cfg.get("port") or 25)
        except (TypeError, ValueError):
            raise ValueError("smtp port must be numeric") from None
        if not 1 <= port <= 65535:
            raise ValueError("smtp port out of range")
        if not str(cfg.get("from") or cfg.get("from_addr") or "").strip():
            raise ValueError("email from address is required")
        to = cfg.get("to") or []
        if isinstance(to, str):
            to = [to]
        if not [item for item in to if "@" in str(item)]:
            raise ValueError("email recipient is required")


def _validate_filter(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    min_severity = str(data.get("min_severity") or "low").strip().lower()
    if min_severity and min_severity not in SEVERITY_RANK:
        raise ValueError(f"unknown min_severity: {min_severity}")
    out = {
        "min_severity": min_severity,
        "task_ids": [str(item) for item in (data.get("task_ids") or []) if str(item).strip()],
        "asset_ids": [str(item) for item in (data.get("asset_ids") or []) if str(item).strip()],
        "include_keywords": [str(item).strip().lower() for item in (data.get("include_keywords") or []) if str(item).strip()],
        "exclude_keywords": [str(item).strip().lower() for item in (data.get("exclude_keywords") or []) if str(item).strip()],
        "on_status_change": bool(data.get("on_status_change", True)),
        "events": [str(item) for item in (data.get("events") or []) if str(item).strip()],
    }
    return out


def _row_to_channel(row: Any, *, mask: bool = True) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    cfg = _json_load(item.get("config"), {})
    item["config"] = _mask_config(item["kind"], cfg) if mask else cfg
    item["filter"] = _json_load(item.get("filter"), {})
    item["enabled"] = bool(item.get("enabled", 1))
    item["secret_keys"] = list(_secret_map(item["kind"]))
    return item


def list_channels(*, mask: bool = True) -> list[dict[str, Any]]:
    """Return configured channels (credentials masked by default)."""
    try:
        rows = _conn().execute("SELECT * FROM notify_channels ORDER BY id").fetchall()
        return [item for row in rows if (item := _row_to_channel(row, mask=mask))]
    except Exception:
        return []


def get_channel(channel_id: int, *, mask: bool = True) -> dict[str, Any] | None:
    """Return one channel by id."""
    row = _conn().execute("SELECT * FROM notify_channels WHERE id = ?", (int(channel_id),)).fetchone()
    return _row_to_channel(row, mask=mask)


def create_channel(
    name: str,
    kind: str,
    config: dict[str, Any],
    *,
    enabled: bool = True,
    mode: str = "realtime",
    filter_spec: dict[str, Any] | None = None,
    rate_per_min: int = 0,
) -> dict[str, Any]:
    """Create a masked-config channel after validating destination and filter."""
    label = str(name or "").strip()
    kind = str(kind or "").strip().lower()
    if not label:
        raise ValueError("channel name is required")
    if len(label) > 120:
        raise ValueError("channel name too long")
    if kind not in KINDS:
        raise ValueError(f"unsupported channel kind: {kind}")
    mode = str(mode or "realtime").strip().lower()
    if mode not in MODES:
        raise ValueError("mode must be realtime or digest")
    if int(rate_per_min or 0) < 0:
        raise ValueError("rate_per_min cannot be negative")
    cfg = dict(config or {})
    _validate_config(kind, cfg)
    filt = _validate_filter(filter_spec or {})
    now = _now()
    conn = _conn()
    try:
        cur = conn.execute(
            "INSERT INTO notify_channels(name, kind, enabled, mode, config, filter, rate_per_min, created, updated) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (label, kind, 1 if enabled else 0, mode, json.dumps(cfg), json.dumps(filt), int(rate_per_min or 0), now, now),
        )
        conn.commit()
    except Exception as exc:
        if "UNIQUE" in str(exc).upper():
            raise ValueError(f"channel name already exists: {label}") from exc
        raise
    return get_channel(int(cur.lastrowid)) or {}


def update_channel(channel_id: int, patch: dict[str, Any]) -> dict[str, Any]:
    """Update a channel with safe secret merge and re-validation."""
    current = get_channel(int(channel_id), mask=False)
    if current is None:
        raise KeyError(f"unknown channel: {channel_id}")
    kind = str(patch.get("kind") or current["kind"]).strip().lower()
    if kind not in KINDS:
        raise ValueError(f"unsupported channel kind: {kind}")
    if kind != current["kind"] and "config" not in patch:
        raise ValueError("changing kind requires a new config")
    cfg = _merge_config(kind, current["config"], patch.get("config") or {}, enabled=bool(patch.get("enabled", current["enabled"])))
    _validate_config(kind, cfg)
    filt = _validate_filter(patch.get("filter", current["filter"]))
    mode = str(patch.get("mode") or current["mode"]).strip().lower()
    if mode not in MODES:
        raise ValueError("mode must be realtime or digest")
    name = str(patch.get("name") or current["name"]).strip()
    if not name:
        raise ValueError("channel name is required")
    try:
        rate = int(patch.get("rate_per_min", current.get("rate_per_min", 0)) or 0)
    except (TypeError, ValueError):
        raise ValueError("rate_per_min must be numeric") from None
    if rate < 0:
        raise ValueError("rate_per_min cannot be negative")
    enabled = bool(patch.get("enabled", current["enabled"]))
    conn = _conn()
    conn.execute(
        "UPDATE notify_channels SET name=?, kind=?, enabled=?, mode=?, config=?, filter=?, rate_per_min=?, updated=? WHERE id=?",
        (
            name[:120],
            kind,
            1 if enabled else 0,
            mode,
            json.dumps(cfg),
            json.dumps(filt),
            rate,
            _now(),
            int(channel_id),
        ),
    )
    conn.commit()
    return get_channel(int(channel_id)) or {}


def delete_channel(channel_id: int) -> bool:
    """Delete a channel; returns False when the id is unknown."""
    conn = _conn()
    cur = conn.execute("DELETE FROM notify_channels WHERE id = ?", (int(channel_id),))
    conn.commit()
    return bool(cur.rowcount)


def _redact_error(exc: Exception | str) -> str:
    import re

    text = _mask(str(exc))
    text = re.sub(r"([?&](?:access_token|key|token|secret|password)=)[^&\s]+", r"\1[REDACTED]", text, flags=re.IGNORECASE)
    text = " ".join(text.split())
    return text[:_MAX_ERROR_CHARS]


def _http_send(
    url: str,
    payload: dict[str, Any] | None,
    *,
    method: str = "POST",
    headers: dict[str, str] | None = None,
    timeout: float = 8.0,
    sign_secret: str = "",
) -> str:
    from modules.notify import url_allowed

    ok, reason = url_allowed(url)
    if not ok:
        raise ValueError(f"target denied: {reason}")

    class _RedirectGuard(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN202
            joined = urllib.parse.urljoin(req.full_url, newurl or "")
            allowed, why = url_allowed(joined)
            if not allowed:
                raise ValueError(f"redirect denied: {why}")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    body = None
    request_headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "LazyOwn-Notify/1.0"}
    request_headers.update({str(k): str(v) for k, v in (headers or {}).items()})
    if payload is not None and method.upper() != "GET":
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if sign_secret:
        raw = body or b""
        signature = hmac.new(str(sign_secret).encode("utf-8"), raw, hashlib.sha256).hexdigest()
        request_headers["X-LazyOwn-Signature"] = f"sha256={signature}"
    req = urllib.request.Request(url, data=body, headers=request_headers, method=method.upper())
    opener = urllib.request.build_opener(_RedirectGuard)
    try:
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(8192)
            return raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        snippet = ""
        try:
            snippet = exc.read(300).decode("utf-8", "replace")
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {snippet[:200]}") from exc


def _send_webhook(channel: dict[str, Any], title: str, text: str) -> str:
    cfg = channel["config"]
    url = str(cfg.get("url") or cfg.get("webhook") or "")
    method = str(cfg.get("method") or "POST").upper()
    headers = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
    payload = {"title": title, "text": text, "event": channel.get("_event", "")}
    return _http_send(url, payload, method=method, headers=headers, sign_secret=str(cfg.get("secret") or ""))


def _send_telegram(channel: dict[str, Any], title: str, text: str) -> str:
    cfg = channel["config"]
    base = str(cfg.get("base_url") or "https://api.telegram.org").rstrip("/")
    token = str(cfg.get("bot_token") or cfg.get("token") or "")
    url = f"{base}/bot{token}/sendMessage"
    payload = {"chat_id": cfg.get("chat_id"), "text": f"{title}\n{text}"[:4096], "disable_web_page_preview": True}
    return _http_send(url, payload)


def _send_dingtalk(channel: dict[str, Any], title: str, text: str) -> str:
    cfg = channel["config"]
    url = str(cfg.get("webhook") or cfg.get("url") or "")
    if not url and cfg.get("access_token"):
        url = "https://oapi.dingtalk.com/robot/send?access_token=" + urllib.parse.quote(str(cfg["access_token"]))
    secret = str(cfg.get("secret") or "")
    if secret:
        stamp = str(int(time.time() * 1000))
        string_to_sign = f"{stamp}\n{secret}".encode()
        digest = hmac.new(secret.encode("utf-8"), string_to_sign, hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(digest).decode())
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}timestamp={stamp}&sign={sign}"
    payload = {"msgtype": "markdown", "markdown": {"title": title[:120], "text": f"### {title}\n\n{text}"}}
    return _http_send(url, payload)


def _send_feishu(channel: dict[str, Any], title: str, text: str) -> str:
    cfg = channel["config"]
    url = str(cfg.get("webhook") or cfg.get("url") or "")
    payload = {"msg_type": "text", "content": {"text": f"{title}\n{text}"}}
    return _http_send(url, payload)


def _send_wecom(channel: dict[str, Any], title: str, text: str) -> str:
    cfg = channel["config"]
    url = str(cfg.get("webhook") or cfg.get("url") or "")
    if not url and cfg.get("key"):
        url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + urllib.parse.quote(str(cfg["key"]))
    payload = {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{text}"}}
    return _http_send(url, payload)


def _send_email(channel: dict[str, Any], title: str, text: str) -> str:
    from email.message import EmailMessage

    cfg = channel["config"]
    host = str(cfg.get("host") or "").strip()
    port = int(cfg.get("port") or 25)
    from_addr = str(cfg.get("from") or cfg.get("from_addr") or "lazyown@localhost")
    to_raw = cfg.get("to") or []
    recipients = [to_raw] if isinstance(to_raw, str) else [str(item) for item in to_raw]
    recipients = [item for item in recipients if "@" in item]
    use_tls = bool(cfg.get("tls", True))
    message = EmailMessage()
    message["Subject"] = f"[LazyOwn] {title}"[:240]
    message["From"] = from_addr
    message["To"] = ", ".join(recipients)
    message.set_content(text)
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        if use_tls:
            smtp.starttls(context=ssl.create_default_context())
        username = str(cfg.get("username") or cfg.get("user") or "")
        if username:
            smtp.login(username, str(cfg.get("password") or ""))
        smtp.send_message(message)
    return "smtp accepted"


def _deliver(channel: dict[str, Any], title: str, text: str) -> str:
    kind = str(channel.get("kind") or "").lower()
    if kind == "telegram":
        return _send_telegram(channel, title, text)
    if kind == "dingtalk":
        return _send_dingtalk(channel, title, text)
    if kind == "feishu":
        return _send_feishu(channel, title, text)
    if kind == "wecom":
        return _send_wecom(channel, title, text)
    if kind == "email":
        return _send_email(channel, title, text)
    return _send_webhook(channel, title, text)


def _filter_matches(filt: dict[str, Any], event_kind: str, severity: str, title: str, body: str, task_id: str, asset_ids: list[str]) -> bool:
    events = filt.get("events") or []
    if events and event_kind not in events:
        return False
    if event_kind == "finding_status_changed" and not bool(filt.get("on_status_change", True)):
        return False
    floor = str(filt.get("min_severity") or "low").lower()
    if SEVERITY_RANK.get(severity.lower(), 0) < SEVERITY_RANK.get(floor, 1):
        return False
    task_ids = [str(item) for item in (filt.get("task_ids") or []) if str(item).strip()]
    if task_ids and str(task_id) not in task_ids:
        return False
    wanted_assets = [str(item) for item in (filt.get("asset_ids") or []) if str(item).strip()]
    if wanted_assets and not (set(wanted_assets) & {str(item) for item in asset_ids}):
        return False
    haystack = f"{title}\n{body}".lower()
    for keyword in filt.get("exclude_keywords") or []:
        if keyword and keyword in haystack:
            return False
    include = [keyword for keyword in (filt.get("include_keywords") or []) if keyword]
    if include and not any(keyword in haystack for keyword in include):
        return False
    return True


def _render(event_kind: str, title: str, body: str) -> str:
    safe_title = _mask(title)[:240]
    safe_body = _mask(body)[:_MAX_BODY_CHARS]
    return f"[{safe_title}] {safe_body}".strip() if safe_body else safe_title


def _record_delivery(
    event_kind: str,
    title: str,
    severity: str,
    finding_id: str,
    task_id: str,
    channel: dict[str, Any],
    state: str,
    attempts: int,
    last_error: str,
    body: str,
) -> dict[str, Any]:
    conn = _conn()
    cur = conn.execute(
        "INSERT INTO notify_deliveries(created, sent, event_kind, title, severity, finding_id, task_id, "
        "channel_id, channel_name, channel_kind, state, attempts, last_error, body) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            _now(),
            _now() if state == "sent" else 0,
            str(event_kind)[:80],
            _mask(title)[:240],
            str(severity)[:20],
            str(finding_id)[:80],
            str(task_id)[:80],
            int(channel.get("id") or 0),
            str(channel.get("name") or "")[:120],
            str(channel.get("kind") or "")[:30],
            state[:20],
            int(attempts),
            _redact_error(last_error),
            _mask(body)[:_MAX_BODY_CHARS],
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM notify_deliveries WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    return dict(row) if row else {}


def _send_to_channel(channel: dict[str, Any], event_kind: str, title: str, body: str, severity: str, finding_id: str, task_id: str) -> dict[str, Any]:
    full = dict(channel)
    full["_event"] = event_kind
    text = _render(event_kind, title, body)
    try:
        result = _deliver(full, _mask(title)[:240], _mask(body)[:_MAX_BODY_CHARS])
        return _record_delivery(event_kind, title, severity, finding_id, task_id, channel, "sent", 1, result, body)
    except Exception as exc:
        return _record_delivery(event_kind, title, severity, finding_id, task_id, channel, "failed", 1, str(exc), body)


def dispatch_event(
    event_kind: str,
    title: str,
    body: str = "",
    *,
    severity: str = "info",
    finding_id: str = "",
    task_id: str = "",
    asset_ids: list[str] | None = None,
    channel_ids: list[int] | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Deliver one event to every enabled matching channel; never raises.

    Returns the delivery rows created for the event.
    """
    try:
        if _setting("enabled", "1") not in ("1", "true", "True", "yes", "on"):
            return []
        rows = _conn().execute("SELECT * FROM notify_channels WHERE enabled = 1 ORDER BY id").fetchall()
    except Exception:
        return []
    created: list[dict[str, Any]] = []
    wanted = {int(item) for item in (channel_ids or [])}
    for row in rows:
        channel = _row_to_channel(row, mask=False)
        if not channel:
            continue
        if wanted and int(channel["id"]) not in wanted:
            continue
        if not force:
            try:
                from modules.loop import runtime_risk

                if runtime_risk.emergency_stop_active():
                    continue
            except Exception:
                pass
        if not force and not _filter_matches(
            channel.get("filter") or {}, event_kind, severity, title, body, task_id, list(asset_ids or [])
        ):
            continue
        if str(channel.get("mode") or "realtime") == "digest" and not force and not wanted:
            try:
                line = f"- [{severity}] {_mask(title)[:180]}"
                conn = _conn()
                conn.execute(
                    "INSERT INTO notify_digest(created, channel_id, event_kind, title, severity, line, sent) VALUES (?, ?, ?, ?, ?, ?, 0)",
                    (_now(), int(channel["id"]), str(event_kind)[:80], _mask(title)[:240], str(severity)[:20], line[:500]),
                )
                conn.commit()
                created.append({"channel": channel["name"], "kind": channel["kind"], "state": "digest_pending"})
            except Exception:
                pass
            continue
        created.append(
            _send_to_channel(channel, event_kind, title, body, severity, finding_id, task_id)
        )
    _maybe_flush_digest()
    return created


def flush_digest(*, force: bool = False) -> list[dict[str, Any]]:
    """Send pending digest rows for channels whose digest window elapsed."""
    rows = _conn().execute("SELECT * FROM notify_digest WHERE sent = 0 ORDER BY id").fetchall()
    if not rows:
        return []
    by_channel: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_channel.setdefault(int(row["channel_id"]), []).append(dict(row))
    out: list[dict[str, Any]] = []
    for channel_id, items in by_channel.items():
        channel = get_channel(channel_id, mask=False)
        if not channel or not channel.get("enabled"):
            continue
        newest = max(float(item.get("created", 0)) for item in items)
        window = _digest_window_sec()
        if not force and _now() - newest < window:
            continue
        lines = [f"Digest: {len(items)} event(s)"]
        lines.extend(str(item.get("line") or "") for item in items[:100])
        body = "\n".join(lines)
        delivery = _send_to_channel(channel, "digest", "LazyOwn digest", body, "info", "", "")
        out.append(delivery)
        conn = _conn()
        conn.execute(
            "UPDATE notify_digest SET sent = 1 WHERE id IN (" + ",".join("?" for _ in items) + ")",
            [int(item["id"]) for item in items],
        )
        conn.commit()
    if out:
        _set_setting("last_digest_flush", str(_now()))
    return out


def _digest_window_sec() -> float:
    raw = _setting("digest_minutes", "30")
    try:
        return max(0.0, float(raw or 30) * 60.0)
    except (TypeError, ValueError):
        return 1800.0


def _maybe_flush_digest() -> None:
    try:
        last = float(_setting("last_digest_flush", "0") or 0)
        if _now() - last >= _digest_window_sec():
            flush_digest()
    except Exception:
        pass


def test_channel(channel_id: int) -> dict[str, Any]:
    """Send a clearly marked test event to one channel, bypassing filters."""
    channel = get_channel(int(channel_id), mask=False)
    if channel is None:
        raise KeyError(f"unknown channel: {channel_id}")
    rows = dispatch_event(
        "test",
        "LazyOwn notification channel test",
        "This is a test message; your notification channel is configured correctly.",
        severity="info",
        channel_ids=[int(channel_id)],
        force=True,
    )
    return rows[0] if rows else {}


def deliveries(
    limit: int = 100,
    state: str = "",
    *,
    channel_id: int = 0,
    event_kind: str = "",
) -> list[dict[str, Any]]:
    """Return recent delivery rows with state/channel/event filters."""
    sql = "SELECT * FROM notify_deliveries"
    clauses: list[str] = []
    params: list[Any] = []
    if state:
        clauses.append("state = ?")
        params.append(str(state))
    if channel_id:
        clauses.append("channel_id = ?")
        params.append(int(channel_id))
    if event_kind:
        clauses.append("event_kind = ?")
        params.append(str(event_kind))
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(500, int(limit or 100))))
    try:
        return [dict(row) for row in _conn().execute(sql, params).fetchall()]
    except Exception:
        return []


def retry_delivery(delivery_id: int) -> dict[str, Any]:
    """Retry one recorded delivery in place, updating attempts and state."""
    conn = _conn()
    row = conn.execute("SELECT * FROM notify_deliveries WHERE id = ?", (int(delivery_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown delivery: {delivery_id}")
    item = dict(row)
    channel = get_channel(int(item.get("channel_id") or 0), mask=False)
    if channel is None:
        raise KeyError(f"channel unavailable for delivery: {delivery_id}")
    attempts = int(item.get("attempts") or 0) + 1
    try:
        result = _deliver(channel, str(item.get("title") or ""), str(item.get("body") or ""))
        conn.execute(
            "UPDATE notify_deliveries SET state = 'sent', attempts = ?, last_error = ?, sent = ? WHERE id = ?",
            (attempts, _redact_error(result), _now(), int(delivery_id)),
        )
    except Exception as exc:
        conn.execute(
            "UPDATE notify_deliveries SET state = 'failed', attempts = ?, last_error = ? WHERE id = ?",
            (attempts, _redact_error(exc), int(delivery_id)),
        )
    conn.commit()
    updated = conn.execute("SELECT * FROM notify_deliveries WHERE id = ?", (int(delivery_id),)).fetchone()
    return dict(updated) if updated else {}


def stats() -> dict[str, Any]:
    """Return channel, delivery and digest counters."""
    try:
        conn = _conn()
        channels = conn.execute("SELECT COUNT(*) AS n FROM notify_channels").fetchone()["n"]
        enabled = conn.execute("SELECT COUNT(*) AS n FROM notify_channels WHERE enabled = 1").fetchone()["n"]
        states = {
            str(row["state"]): int(row["n"])
            for row in conn.execute("SELECT state, COUNT(*) AS n FROM notify_deliveries GROUP BY state").fetchall()
        }
        pending_digest = conn.execute("SELECT COUNT(*) AS n FROM notify_digest WHERE sent = 0").fetchone()["n"]
        return {
            "channels": int(channels),
            "enabled": int(enabled),
            "deliveries": int(sum(states.values())),
            "states": states,
            "digest_pending": int(pending_digest),
            "digest_minutes": _digest_window_sec() / 60.0,
        }
    except Exception:
        return {"channels": 0, "enabled": 0, "deliveries": 0, "states": {}, "digest_pending": 0, "digest_minutes": 30.0}


def set_settings(data: dict[str, Any]) -> dict[str, Any]:
    """Update global notification settings (enabled, digest_minutes)."""
    if "enabled" in data:
        _set_setting("enabled", "1" if bool(data.get("enabled")) else "0")
    if "digest_minutes" in data:
        try:
            minutes = max(1.0, min(1440.0, float(data.get("digest_minutes") or 30)))
        except (TypeError, ValueError):
            raise ValueError("digest_minutes must be numeric") from None
        _set_setting("digest_minutes", str(minutes))
    return {
        "enabled": _setting("enabled", "1") in ("1", "true", "True", "yes", "on"),
        "digest_minutes": _digest_window_sec() / 60.0,
    }


__all__ = [
    "DESTINATION_KEYS",
    "KINDS",
    "MODES",
    "SECRET_KEYS",
    "create_channel",
    "delete_channel",
    "deliveries",
    "dispatch_event",
    "flush_digest",
    "get_channel",
    "retry_delivery",
    "list_channels",
    "set_settings",
    "stats",
    "test_channel",
    "update_channel",
]
