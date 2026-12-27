"""Threat-intelligence hub for the autonomous loop.

Feeds are registered with license and trust level. Imported content is parsed
into immutable rule versions or normalized indicators, never promoted to
active without explicit approval, and malformed documents stay quarantined
with their parser reason. Rollback appends a new version rather than rewriting
history.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit

import yaml

from modules.loop import state_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS ti_feeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    url TEXT DEFAULT '',
    license TEXT NOT NULL,
    trust_level TEXT NOT NULL DEFAULT 'untrusted',
    active INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL,
    source_type TEXT DEFAULT '',
    source_uri TEXT DEFAULT '',
    license_url TEXT DEFAULT '',
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ti_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_id INTEGER DEFAULT 0,
    rule_type TEXT NOT NULL,
    name TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    version INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ti_rule_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL,
    approved_by TEXT DEFAULT '',
    approved_at REAL DEFAULT 0,
    reason TEXT DEFAULT '',
    created REAL NOT NULL,
    UNIQUE(rule_id, version)
);
CREATE TABLE IF NOT EXISTS ti_indicators (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    value_norm TEXT NOT NULL,
    indicator_type TEXT NOT NULL,
    original TEXT DEFAULT '',
    source TEXT DEFAULT '',
    feed_id INTEGER DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    dedupe_hash TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS ti_quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_id INTEGER DEFAULT 0,
    content_type TEXT DEFAULT '',
    body TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    created REAL NOT NULL,
    status TEXT DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS ti_sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_id INTEGER DEFAULT 0,
    started REAL NOT NULL,
    finished REAL NOT NULL,
    imported INTEGER DEFAULT 0,
    quarantined INTEGER DEFAULT 0,
    activated INTEGER DEFAULT 0,
    error TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ti_stix_objects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_id INTEGER DEFAULT 0,
    stix_id TEXT DEFAULT '',
    object_type TEXT DEFAULT '',
    content_hash TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'imported',
    created REAL NOT NULL,
    UNIQUE(feed_id, stix_id, content_hash)
);
CREATE TABLE IF NOT EXISTS ti_rule_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    actor TEXT DEFAULT '',
    action TEXT NOT NULL,
    rule_id INTEGER DEFAULT 0,
    detail TEXT DEFAULT ''
);
"""

TRUST_LEVELS = frozenset({"trusted", "untrusted", "quarantined"})
FORMATS = frozenset({"auto", "sigma", "yara", "suricata", "stix", "json"})
RULE_STATUSES = frozenset({"draft", "validated", "approved", "active", "quarantined", "rejected"})
RULE_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"validated", "approved", "active", "quarantined", "rejected"}),
    "validated": frozenset({"approved", "active", "draft", "quarantined", "rejected"}),
    "approved": frozenset({"active", "draft", "quarantined"}),
    "quarantined": frozenset({"draft", "rejected"}),
    "rejected": frozenset({"draft"}),
    "active": frozenset({"quarantined", "draft"}),
}
MAX_SIGMA_BYTES = 256 * 1024
MAX_STIX_BYTES = 2 * 1024 * 1024
MAX_STIX_OBJECTS = 5000
_IOC_TYPES = ("ipv4", "ipv6", "domain", "url", "sha256", "sha1", "md5")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_SHA1_RE = re.compile(r"^[a-f0-9]{40}$")
_MD5_RE = re.compile(r"^[a-f0-9]{32}$")
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?!-)(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}$")
_STIX_PATTERNS = (
    ("ipv4", re.compile(r"ipv4-addr:value\s*=\s*'([^']+)'")),
    ("ipv6", re.compile(r"ipv6-addr:value\s*=\s*'([^']+)'")),
    ("domain", re.compile(r"domain-name:value\s*=\s*'([^']+)'")),
    ("url", re.compile(r"url:value\s*=\s*'([^']+)'")),
    ("sha256", re.compile(r"hashes\.'?SHA-256'?\s*=\s*'([^']+)'")),
    ("sha1", re.compile(r"hashes\.'?SHA-1'?\s*=\s*'([^']+)'")),
    ("md5", re.compile(r"hashes\.'?MD5'?\s*=\s*'([^']+)'")),
)


def _conn():
    import sqlite3

    conn = state_db.ensure_schema(SCHEMA, "threat_intel_hub")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ti_quarantine)").fetchall()}
        if "status" not in columns:
            conn.execute("ALTER TABLE ti_quarantine ADD COLUMN status TEXT DEFAULT 'pending'")
            conn.commit()
        feed_columns = {row[1] for row in conn.execute("PRAGMA table_info(ti_feeds)").fetchall()}
        for column in ("source_type", "source_uri", "license_url", "notes"):
            if column not in feed_columns:
                conn.execute(f"ALTER TABLE ti_feeds ADD COLUMN {column} TEXT DEFAULT ''")
        if feed_columns and any(column not in feed_columns for column in ("source_type", "source_uri", "license_url", "notes")):
            conn.commit()
    except sqlite3.Error:
        pass
    return conn


def _feed_view(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["source_uri"] = str(item.get("source_uri") or item.get("url") or "")
    item["url"] = str(item.get("url") or item.get("source_uri") or "")
    item["enabled"] = bool(item.get("active", 1))
    item["active"] = bool(item.get("active", 1))
    return item


def _audit(actor: str, action: str, rule_id: int = 0, detail: str = "") -> None:
    try:
        conn = _conn()
        conn.execute(
            "INSERT INTO ti_rule_audit(ts, actor, action, rule_id, detail) VALUES (?, ?, ?, ?, ?)",
            (time.time(), str(actor)[:80], str(action)[:80], int(rule_id or 0), str(detail)[:300]),
        )
        conn.commit()
    except Exception:
        pass


def register_feed(
    name: str,
    url: str,
    license_name: str,
    trust_level: str = "untrusted",
    *,
    source_type: str = "",
    source_uri: str = "",
    license_url: str = "",
    notes: str = "",
    enabled: bool = True,
) -> dict[str, Any]:
    """Register or update a feed with its license and trust level."""
    key = str(name or "").strip().lower()
    lic = str(license_name or "").strip()
    trust = str(trust_level or "untrusted").strip().lower()
    if not key:
        raise ValueError("feed name is required")
    if not lic:
        raise ValueError("feed license is required")
    if trust not in TRUST_LEVELS:
        raise ValueError(f"unknown trust level: {trust}")
    uri = str(source_uri or url or "").strip()[:500]
    conn = _conn()
    conn.execute(
        "INSERT INTO ti_feeds(name, url, license, trust_level, active, created, source_type, source_uri, license_url, notes) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET url=excluded.url, license=excluded.license, "
        "trust_level=excluded.trust_level, active=excluded.active, source_type=excluded.source_type, "
        "source_uri=excluded.source_uri, license_url=excluded.license_url, notes=excluded.notes",
        (
            key,
            uri,
            lic[:120],
            trust,
            1 if enabled else 0,
            time.time(),
            str(source_type or "")[:60],
            uri,
            str(license_url or "")[:500],
            str(notes or "")[:1000],
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM ti_feeds WHERE name = ?", (key,)).fetchone()
    return _feed_view(row)


def ensure_default_feed() -> dict[str, Any]:
    """Return the manual operator feed, creating it when absent."""
    for row in list_feeds():
        if str(row.get("name")) == "manual":
            return row
    return register_feed(
        "manual",
        "",
        "operator-provided",
        "untrusted",
        source_type="manual",
        notes="Manual operator supplied intelligence imports",
    )


def list_feeds() -> list[dict[str, Any]]:
    """Return registered feeds."""
    try:
        return [_feed_view(row) for row in _conn().execute("SELECT * FROM ti_feeds ORDER BY id").fetchall()]
    except Exception:
        return []


def set_feed_active(feed_id: int, active: bool, actor: str = "operator", reason: str = "") -> dict[str, Any]:
    """Enable or disable one intelligence feed."""
    conn = _conn()
    row = conn.execute("SELECT * FROM ti_feeds WHERE id = ?", (int(feed_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown feed: {feed_id}")
    conn.execute("UPDATE ti_feeds SET active = ? WHERE id = ?", (1 if active else 0, int(feed_id)))
    conn.commit()
    _audit(actor, "feed_enable" if active else "feed_disable", 0, f"feed={feed_id} {reason}")
    return _feed_view(conn.execute("SELECT * FROM ti_feeds WHERE id = ?", (int(feed_id),)).fetchone())


def _quarantine(feed_id: int, content_type: str, body: str, reason: str) -> dict[str, Any]:
    conn = _conn()
    cur = conn.execute(
        "INSERT INTO ti_quarantine(feed_id, content_type, body, reason, created) VALUES (?, ?, ?, ?, ?)",
        (int(feed_id or 0), str(content_type)[:40], str(body)[:4000], str(reason)[:300], time.time()),
    )
    conn.commit()
    return {"id": int(cur.lastrowid), "reason": str(reason)[:300]}


def _add_rule(feed_id: int, rule_type: str, name: str, body: str) -> dict[str, Any]:
    conn = _conn()
    now = time.time()
    cur = conn.execute(
        "INSERT INTO ti_rules(feed_id, rule_type, name, body, status, version, created, updated) "
        "VALUES (?, ?, ?, ?, 'draft', 1, ?, ?)",
        (int(feed_id or 0), str(rule_type)[:20], str(name)[:250], body, now, now),
    )
    rule_id = int(cur.lastrowid)
    conn.execute(
        "INSERT INTO ti_rule_versions(rule_id, version, body, status, created) VALUES (?, 1, ?, 'draft', ?)",
        (rule_id, body, now),
    )
    conn.commit()
    return {"rule_id": rule_id, "name": str(name)[:250], "rule_type": str(rule_type), "status": "draft", "version": 1}


def _parse_sigma(text: str) -> tuple[list[dict[str, str]], list[str]]:
    entries: list[dict[str, str]] = []
    errors: list[str] = []
    try:
        docs = list(yaml.safe_load_all(text))
    except yaml.YAMLError as exc:
        return [], [f"sigma yaml parse error: {str(exc)[:200]}"]
    for index, doc in enumerate(docs):
        if doc is None:
            continue
        if not isinstance(doc, dict):
            errors.append(f"sigma document {index} is not a mapping")
            continue
        name = str(doc.get("title") or "").strip()
        detection = doc.get("detection")
        if not name or not isinstance(detection, dict) or not detection:
            errors.append(f"sigma document {index} lacks title or detection")
            continue
        entries.append(
            {
                "rule_type": "sigma",
                "name": name,
                "body": yaml.safe_dump(doc, sort_keys=False, allow_unicode=True),
            }
        )
    if not entries and not errors:
        errors.append("sigma document is empty")
    return entries, errors


def _parse_yara(text: str) -> tuple[list[dict[str, str]], list[str]]:
    entries: list[dict[str, str]] = []
    errors: list[str] = []
    pattern = re.compile(r"(?ms)^\s*(?:private\s+|global\s+)*rule\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{.*?\}")
    for match in pattern.finditer(text):
        name = match.group(1)
        body = match.group(0).strip()
        if not body.endswith("}"):
            errors.append(f"yara rule {name} is truncated")
            continue
        entries.append({"rule_type": "yara", "name": name, "body": body})
    if not entries and not errors:
        errors.append("yara document has no complete rule")
    return entries, errors


def _parse_suricata(text: str) -> tuple[list[dict[str, str]], list[str]]:
    entries: list[dict[str, str]] = []
    errors: list[str] = []
    for line_no, raw in enumerate(str(text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not re.match(r"^(alert|drop|pass|reject|rejectsrc|rejectdst|rejectboth)\s+", line):
            errors.append(f"suricata line {line_no} is not a rule action")
            continue
        sid = re.search(r"\bsid\s*:\s*(\d+)", line)
        if not sid:
            errors.append(f"suricata line {line_no} lacks sid")
            continue
        entries.append({"rule_type": "suricata", "name": f"suricata-{sid.group(1)}", "body": line})
    if not entries and not errors:
        errors.append("suricata document is empty")
    return entries, errors


def normalize_indicator(value: str, kind: str = "") -> tuple[str, str] | None:
    """Return ``(normalized, type)`` or None when invalid.

    Args:
        value: Raw indicator value.
        kind: Optional hint (ipv4, ipv6, domain, url, sha256, sha1, md5).

    Returns:
        Canonical value and type, or None when the value is invalid.
    """
    raw = str(value or "").strip().strip("'\"")
    hint = str(kind or "").strip().lower()
    if not raw:
        return None
    try:
        addr = ipaddress.ip_address(raw)
        return str(addr), ("ipv4" if addr.version == 4 else "ipv6")
    except ValueError:
        pass
    lowered = raw.lower()
    if lowered.startswith(("http://", "https://")):
        try:
            parts = urlsplit(lowered)
            path = parts.path.rstrip("/") or "/"
            query = f"?{parts.query}" if parts.query else ""
            port_part = f":{parts.port}" if parts.port else ""
            return f"{parts.scheme}://{(parts.hostname or '').lower()}{port_part}{path}{query}", "url"
        except ValueError:
            return None
    if _SHA256_RE.match(lowered):
        return lowered, "sha256"
    if _SHA1_RE.match(lowered):
        return lowered, "sha1"
    if _MD5_RE.match(lowered):
        return lowered, "md5"
    domain = lowered.rstrip(".")
    if _DOMAIN_RE.match(domain) and (not hint or hint == "domain"):
        return domain, "domain"
    if hint in _IOC_TYPES:
        return (lowered, hint) if lowered else None
    return None


def _store_indicator(value: str, kind: str, feed_id: int, source: str = "") -> dict[str, Any] | None:
    normalized = normalize_indicator(value, kind)
    if normalized is None:
        return None
    value_norm, indicator_type = normalized
    digest = hashlib.sha256(f"{indicator_type}:{value_norm}".encode()).hexdigest()
    conn = _conn()
    now = time.time()
    conn.execute(
        "INSERT INTO ti_indicators(value_norm, indicator_type, original, source, feed_id, active, first_seen, last_seen, dedupe_hash) "
        "VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?) ON CONFLICT(dedupe_hash) DO UPDATE SET last_seen=excluded.last_seen",
        (value_norm, indicator_type, str(value)[:300], str(source)[:200], int(feed_id or 0), now, now, digest),
    )
    conn.commit()
    return {"value": value_norm, "type": indicator_type}


def _parse_stix(text: str) -> tuple[list[dict[str, str]], list[str], list[dict[str, str]]]:
    entries: list[dict[str, str]] = []
    errors: list[str] = []
    indicators: list[dict[str, str]] = []
    try:
        bundle = json.loads(text)
    except ValueError as exc:
        return [], [f"stix json parse error: {str(exc)[:160]}"], []
    if not isinstance(bundle, dict) or str(bundle.get("type")) != "bundle" or not isinstance(bundle.get("objects"), list):
        return [], ["stix document is not a bundle"], []
    if len(bundle.get("objects") or []) > MAX_STIX_OBJECTS:
        return [], [f"stix bundle exceeds {MAX_STIX_OBJECTS} object cap"], []
    for index, obj in enumerate(bundle.get("objects") or []):
        if not isinstance(obj, dict):
            errors.append(f"stix object {index} is not an object")
            continue
        if str(obj.get("type")) != "indicator":
            continue
        pattern = str(obj.get("pattern") or "")
        found = False
        for kind, regex in _STIX_PATTERNS:
            for raw in regex.findall(pattern):
                if normalize_indicator(raw, kind) is None:
                    errors.append(f"stix object {index} has invalid {kind} indicator")
                    continue
                indicators.append({"value": raw, "type": kind})
                found = True
        if not found:
            errors.append(f"stix object {index} has no supported indicator")
        else:
            entries.append(
                {
                    "rule_type": "stix",
                    "name": str(obj.get("name") or f"stix-indicator-{index}"),
                    "body": json.dumps(obj, sort_keys=True)[:4000],
                }
            )
    return entries, errors, indicators


def import_content(feed_id: int, content: str, fmt: str = "auto") -> dict[str, Any]:
    """Import feed content into draft rules/indicators or quarantine.

    Args:
        feed_id: Registered feed id.
        content: Raw document text.
        fmt: One of :data:`FORMATS`; ``auto`` detects by shape.

    Returns:
        Summary with imported, quarantined and activated counts.
    """
    started = time.time()
    feed = _conn().execute("SELECT id FROM ti_feeds WHERE id = ?", (int(feed_id or 0),)).fetchone()
    if feed is None:
        raise KeyError(f"unknown feed: {feed_id}")
    text = str(content or "")
    choice = str(fmt or "auto").lower()
    if choice not in FORMATS:
        raise ValueError(f"unknown format: {fmt}")
    if choice == "auto":
        stripped = text.lstrip()
        if stripped.startswith("{"):
            choice = "stix"
        elif re.search(r"(?m)^\s*(?:private\s+|global\s+)*rule\s+\w+", text):
            choice = "yara"
        elif re.search(r"(?m)^\s*(alert|drop|pass|reject)\s+", text):
            choice = "suricata"
        else:
            choice = "sigma"
    max_bytes = MAX_STIX_BYTES if choice == "stix" else MAX_SIGMA_BYTES
    if len(text.encode("utf-8", errors="replace")) > max_bytes:
        raise ValueError(f"content exceeds {choice} size cap ({max_bytes} bytes)")
    entries: list[dict[str, str]] = []
    errors: list[str] = []
    indicators: list[dict[str, str]] = []
    if choice == "sigma":
        entries, errors = _parse_sigma(text)
    elif choice == "yara":
        entries, errors = _parse_yara(text)
    elif choice == "suricata":
        entries, errors = _parse_suricata(text)
    elif choice == "stix":
        entries, errors, indicators = _parse_stix(text)
        _store_stix_objects(feed_id, text, errors)
    elif choice == "json":
        try:
            data = json.loads(text)
            rows = data if isinstance(data, list) else (data.get("indicators") if isinstance(data, dict) else [])
            if not isinstance(rows, list):
                raise ValueError("json import needs a list")
            for item in rows:
                if not isinstance(item, dict):
                    errors.append("json indicator row is not an object")
                    continue
                value = str(item.get("value") or item.get("indicator") or "")
                kind = str(item.get("type") or "")
                if normalize_indicator(value, kind) is None:
                    errors.append(f"invalid indicator: {value[:80]}")
                else:
                    indicators.append({"value": value, "type": kind})
            if not indicators and not errors:
                errors.append("json document has no indicators")
        except ValueError as exc:
            errors = [f"json parse error: {str(exc)[:160]}"]
    quarantine_ids: list[int] = []
    if errors and not entries and not indicators:
        for error in errors:
            quarantine_ids.append(int(_quarantine(feed_id, choice, text, error)["id"]))
    elif errors:
        for error in errors[:20]:
            quarantine_ids.append(int(_quarantine(feed_id, choice, error[:500], error)["id"]))
    imported_rules: list[dict[str, Any]] = []
    for entry in entries:
        imported_rules.append(_add_rule(feed_id, entry["rule_type"], entry["name"], entry["body"]))
    stored_ind: list[dict[str, Any]] = []
    for item in indicators:
        stored = _store_indicator(item["value"], item["type"], feed_id, source=f"feed:{feed_id}")
        if stored:
            stored_ind.append(stored)
        else:
            quarantine_ids.append(int(_quarantine(feed_id, choice, item["value"], "indicator normalization failed")["id"]))
    finished = time.time()
    conn = _conn()
    cur = conn.execute(
        "INSERT INTO ti_sync_runs(feed_id, started, finished, imported, quarantined, activated, error) "
        "VALUES (?, ?, ?, ?, ?, 0, ?)",
        (feed_id, started, finished, len(imported_rules) + len(stored_ind), len(quarantine_ids), "; ".join(errors)[:300]),
    )
    conn.commit()
    return {
        "sync_id": int(cur.lastrowid),
        "feed_id": int(feed_id),
        "format": choice,
        "rules": imported_rules,
        "indicators": stored_ind,
        "imported": len(imported_rules) + len(stored_ind),
        "quarantined": len(quarantine_ids),
        "quarantine_ids": quarantine_ids,
        "errors": errors,
    }


def _store_stix_objects(feed_id: int, text: str, errors: list[str] | None = None) -> list[dict[str, Any]]:
    """Persist parsed STIX bundle objects with dedupe and import status."""
    try:
        bundle = json.loads(str(text or ""))
    except ValueError:
        return []
    if not isinstance(bundle, dict) or not isinstance(bundle.get("objects"), list):
        return []
    conn = _conn()
    now = time.time()
    out: list[dict[str, Any]] = []
    error_text = "; ".join(errors or [])
    for obj in bundle.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        raw = json.dumps(obj, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        status = "quarantined" if error_text else "imported"
        conn.execute(
            "INSERT INTO ti_stix_objects(feed_id, stix_id, object_type, content_hash, body, status, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(feed_id, stix_id, content_hash) DO NOTHING",
            (
                int(feed_id or 0),
                str(obj.get("id") or "")[:120],
                str(obj.get("type") or "")[:60],
                digest,
                raw[:8000],
                status,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM ti_stix_objects WHERE feed_id = ? AND stix_id = ? AND content_hash = ?",
            (int(feed_id or 0), str(obj.get("id") or "")[:120], digest),
        ).fetchone()
        if row:
            out.append(dict(row))
    conn.commit()
    return out


def list_stix_objects(status: str = "", limit: int = 200) -> list[dict[str, Any]]:
    """Return stored STIX objects with optional status filter."""
    try:
        sql = "SELECT * FROM ti_stix_objects"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(str(status))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(1000, int(limit or 200))))
        return [dict(row) for row in _conn().execute(sql, params).fetchall()]
    except Exception:
        return []


def list_imports(status: str = "", limit: int = 200) -> list[dict[str, Any]]:
    """Return quarantine/import rows including bodies for operator review."""
    try:
        sql = "SELECT * FROM ti_quarantine"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(str(status))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(1000, int(limit or 200))))
        return [dict(row) for row in _conn().execute(sql, params).fetchall()]
    except Exception:
        return []


def import_indicators(feed_id: int, items: list[Any], actor: str = "operator") -> dict[str, Any]:
    """Import raw indicator rows through the json import path."""
    rows = []
    for item in items or []:
        if isinstance(item, str):
            rows.append({"value": item, "type": ""})
        elif isinstance(item, dict):
            rows.append({"value": str(item.get("value") or item.get("indicator") or ""), "type": str(item.get("type") or "")})
    if not rows:
        raise ValueError("at least one indicator is required")
    result = import_content(int(feed_id), json.dumps({"indicators": rows}), fmt="json")
    _audit(actor, "indicator_import", 0, f"feed={feed_id} imported={result.get('imported', 0)}")
    return result


def import_stix(feed_id: int, content: str, actor: str = "operator") -> dict[str, Any]:
    """Import a STIX bundle and return the stored objects summary."""
    result = import_content(int(feed_id), content, fmt="stix")
    result["objects"] = list_stix_objects(limit=500)[: max(1, int(result.get("imported", 0) or 0))]
    _audit(actor, "stix_import", 0, f"feed={feed_id} imported={result.get('imported', 0)}")
    return result


def sync_feed_documents(feed_id: int, documents: list[str], actor: str = "operator", fmt: str = "auto") -> dict[str, Any]:
    """Import an operator-supplied batch of documents as one sync summary."""
    docs = [str(doc) for doc in (documents or []) if str(doc).strip()]
    if not docs:
        raise ValueError("at least one document is required")
    if len(docs) > 500:
        raise ValueError("at most 500 documents per sync")
    feed = _conn().execute("SELECT id FROM ti_feeds WHERE id = ?", (int(feed_id or 0),)).fetchone()
    if feed is None:
        raise KeyError(f"unknown feed: {feed_id}")
    imported = 0
    rejected = 0
    first_error = ""
    last_sync = 0
    for doc in docs:
        try:
            result = import_content(int(feed_id), doc, fmt=fmt)
            last_sync = int(result.get("sync_id", 0) or last_sync)
            if int(result.get("imported", 0) or 0) > 0:
                imported += 1
            else:
                rejected += 1
                if not first_error:
                    first_error = "; ".join(result.get("errors") or [])[:300]
        except Exception as exc:
            rejected += 1
            if not first_error:
                first_error = str(exc)[:300]
    status = "succeeded" if imported and not rejected else ("partial" if imported else "failed")
    _audit(actor, "source_sync", 0, f"feed={feed_id} imported={imported} rejected={rejected}")
    return {
        "run_id": last_sync,
        "feed_id": int(feed_id),
        "status": status,
        "imported": imported,
        "rejected": rejected,
        "error": first_error,
    }


def approve_rule(rule_id: int, actor: str, reason: str = "") -> dict[str, Any]:
    """Activate one draft rule after explicit authorization."""
    from modules.loop import rbac

    if not rbac.authorize(actor, "manage_intel"):
        raise PermissionError(f"{actor} lacks permission 'manage_intel'")
    conn = _conn()
    row = conn.execute("SELECT * FROM ti_rules WHERE id = ?", (int(rule_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown rule: {rule_id}")
    if str(row["status"]) == "active":
        return get_rule(int(rule_id)) or {}
    now = time.time()
    conn.execute("UPDATE ti_rules SET status = 'active', updated = ? WHERE id = ?", (now, int(rule_id)))
    conn.execute(
        "UPDATE ti_rule_versions SET status = 'active', approved_by = ?, approved_at = ?, reason = ? "
        "WHERE rule_id = ? AND version = ?",
        (str(actor)[:80], now, str(reason)[:300], int(rule_id), int(row["version"])),
    )
    conn.commit()
    _audit(actor, "activate", int(rule_id), reason)
    return get_rule(int(rule_id)) or {}


def revise_rule(rule_id: int, body: str, actor: str, reason: str = "") -> dict[str, Any]:
    """Append a new draft version for an existing rule."""
    from modules.loop import rbac

    if not rbac.authorize(actor, "manage_intel"):
        raise PermissionError(f"{actor} lacks permission 'manage_intel'")
    conn = _conn()
    row = conn.execute("SELECT * FROM ti_rules WHERE id = ?", (int(rule_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown rule: {rule_id}")
    text = str(body or "").strip()
    if not text:
        raise ValueError("rule body is required")
    new_version = int(row["version"]) + 1
    now = time.time()
    conn.execute(
        "UPDATE ti_rules SET body = ?, version = ?, status = 'draft', updated = ? WHERE id = ?",
        (text, new_version, now, int(rule_id)),
    )
    conn.execute(
        "INSERT INTO ti_rule_versions(rule_id, version, body, status, reason, created) VALUES (?, ?, ?, 'draft', ?, ?)",
        (int(rule_id), new_version, text, str(reason)[:300], now),
    )
    conn.commit()
    _audit(actor, "revise", int(rule_id), f"version {new_version}: {reason}")
    return get_rule(int(rule_id)) or {}


def rollback_rule(rule_id: int, actor: str, reason: str = "") -> dict[str, Any]:
    """Append a new version restoring the previous activation body."""
    from modules.loop import rbac

    if not rbac.authorize(actor, "manage_releases"):
        raise PermissionError(f"{actor} lacks permission 'manage_releases'")
    conn = _conn()
    row = conn.execute("SELECT * FROM ti_rules WHERE id = ?", (int(rule_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown rule: {rule_id}")
    versions = conn.execute(
        "SELECT * FROM ti_rule_versions WHERE rule_id = ? ORDER BY version DESC", (int(rule_id),)
    ).fetchall()
    active_history = [item for item in versions if str(item["status"]) == "active"]
    if len(active_history) < 2:
        raise ValueError("no previous active version to roll back to")
    previous = active_history[1]
    new_version = int(row["version"]) + 1
    now = time.time()
    conn.execute(
        "UPDATE ti_rules SET body = ?, version = ?, status = 'active', updated = ? WHERE id = ?",
        (str(previous["body"]), new_version, now, int(rule_id)),
    )
    conn.execute(
        "INSERT INTO ti_rule_versions(rule_id, version, body, status, approved_by, approved_at, reason, created) "
        "VALUES (?, ?, ?, 'active', ?, ?, ?, ?)",
        (int(rule_id), new_version, str(previous["body"]), str(actor)[:80], now, str(reason or "rollback")[:300], now),
    )
    conn.commit()
    _audit(actor, "rollback", int(rule_id), f"restored version {previous['version']} as {new_version}")
    return get_rule(int(rule_id)) or {}


def transition_rule(rule_id: int, status: str, actor: str, reason: str = "") -> dict[str, Any]:
    """Advance a rule through its lifecycle with an explicit audited transition."""
    from modules.loop import rbac

    target = str(status or "").strip().lower()
    if target not in RULE_STATUSES:
        raise ValueError(f"unknown rule status: {status}")
    if not rbac.authorize(actor, "manage_intel"):
        raise PermissionError(f"{actor} lacks permission 'manage_intel'")
    conn = _conn()
    row = conn.execute("SELECT * FROM ti_rules WHERE id = ?", (int(rule_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown rule: {rule_id}")
    current = str(row["status"])
    if target == current:
        return get_rule(int(rule_id)) or {}
    allowed = RULE_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise ValueError(f"illegal transition {current} -> {target}")
    now = time.time()
    approval_by = str(actor)[:80] if target == "active" else ""
    approval_at = now if target == "active" else 0.0
    conn.execute("UPDATE ti_rules SET status = ?, updated = ? WHERE id = ?", (target, now, int(rule_id)))
    conn.execute(
        "UPDATE ti_rule_versions SET status = ?, approved_by = CASE WHEN ? != '' THEN ? ELSE approved_by END, "
        "approved_at = CASE WHEN ? > 0 THEN ? ELSE approved_at END, reason = ? "
        "WHERE rule_id = ? AND version = ?",
        (target, approval_by, approval_by, approval_at, approval_at, str(reason)[:300], int(rule_id), int(row["version"])),
    )
    conn.commit()
    _audit(actor, f"transition:{target}", int(rule_id), f"{current} -> {target}: {reason}")
    return get_rule(int(rule_id)) or {}


def rule_versions(rule_id: int) -> list[dict[str, Any]]:
    """Return full immutable version history with bodies for one rule."""
    row = _conn().execute("SELECT id FROM ti_rules WHERE id = ?", (int(rule_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown rule: {rule_id}")
    rows = _conn().execute(
        "SELECT version, status, body, approved_by, approved_at, reason, created "
        "FROM ti_rule_versions WHERE rule_id = ? ORDER BY version",
        (int(rule_id),),
    ).fetchall()
    return [dict(version) for version in rows]


def resolve_quarantine(quarantine_id: int, promote: bool, actor: str, reason: str = "") -> dict[str, Any]:
    """Promote a quarantined import into draft rules or reject it."""
    from modules.loop import rbac

    if not rbac.authorize(actor, "manage_intel"):
        raise PermissionError(f"{actor} lacks permission 'manage_intel'")
    conn = _conn()
    row = conn.execute("SELECT * FROM ti_quarantine WHERE id = ?", (int(quarantine_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown quarantine row: {quarantine_id}")
    item = dict(row)
    if str(item.get("status") or "pending") != "pending":
        raise ValueError(f"quarantine row is {item.get('status')}")
    result: dict[str, Any] = {}
    if promote:
        fmt = str(item.get("content_type") or "auto")
        if fmt not in FORMATS:
            fmt = "auto"
        try:
            result = import_content(int(item.get("feed_id") or 0), str(item.get("body") or ""), fmt=fmt)
            status = "promoted" if result.get("imported", 0) > 0 else "rejected"
        except Exception as exc:
            result = {"error": str(exc)[:300]}
            status = "rejected"
    else:
        status = "rejected"
        result = {"rejected": True, "reason": str(reason)[:300]}
    conn.execute("UPDATE ti_quarantine SET status = ? WHERE id = ?", (status, int(quarantine_id)))
    conn.commit()
    _audit(actor, f"quarantine_{status}", 0, f"quarantine={quarantine_id} {reason}")
    return {"id": int(quarantine_id), "status": status, "result": result}


def get_rule(rule_id: int) -> dict[str, Any] | None:
    """Return one rule plus its version history."""
    try:
        conn = _conn()
        row = conn.execute("SELECT * FROM ti_rules WHERE id = ?", (int(rule_id),)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["versions"] = [
            dict(version)
            for version in conn.execute(
                "SELECT version, status, body, approved_by, approved_at, reason, created FROM ti_rule_versions "
                "WHERE rule_id = ? ORDER BY version",
                (int(rule_id),),
            ).fetchall()
        ]
        return item
    except Exception:
        return None


def list_rules(status: str = "") -> list[dict[str, Any]]:
    """List rules, optionally filtered by status."""
    try:
        conn = _conn()
        sql = "SELECT * FROM ti_rules"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY id"
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    except Exception:
        return []


def list_indicators(active_only: bool = True) -> list[dict[str, Any]]:
    """List normalized indicators."""
    try:
        sql = "SELECT * FROM ti_indicators"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY id"
        return [dict(row) for row in _conn().execute(sql).fetchall()]
    except Exception:
        return []


def quarantine_rows(limit: int = 100) -> list[dict[str, Any]]:
    """Return quarantined import rows."""
    try:
        rows = _conn().execute(
            "SELECT id, feed_id, content_type, reason, status, created FROM ti_quarantine ORDER BY id DESC LIMIT ?",
            (max(1, int(limit or 100)),),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def sync_runs(limit: int = 50) -> list[dict[str, Any]]:
    """Return recent sync audit rows."""
    try:
        rows = _conn().execute(
            "SELECT * FROM ti_sync_runs ORDER BY id DESC LIMIT ?", (max(1, int(limit or 50)),)
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def _rule_literals(rule_type: str, body: str) -> list[str]:
    literals: list[str] = []
    if rule_type == "sigma":
        try:
            doc = yaml.safe_load(body)
        except yaml.YAMLError:
            return []
        detection = doc.get("detection") if isinstance(doc, dict) else None
        if isinstance(detection, dict):
            for value in detection.values():
                if isinstance(value, str) and len(value.strip()) >= 4:
                    literals.append(value.strip())
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, str) and len(item.strip()) >= 4:
                            literals.append(item.strip())
                elif isinstance(value, dict):
                    for item in value.values():
                        if isinstance(item, str) and len(item.strip()) >= 4:
                            literals.append(item.strip())
    elif rule_type in ("suricata", "yara"):
        for match in re.findall(r'"([^"]{4,120})"', body):
            literals.append(match)
        for match in re.findall(r"\$[A-Za-z0-9_]+\s*=\s*\"([^\"]{4,120})\"", body):
            literals.append(match)
    return [item.lower() for item in literals[:20] if len(item.strip()) >= 4]


def signals_for_text(text: str) -> list[dict[str, Any]]:
    """Return runtime-risk signal mappings for active IOCs and rules.

    Args:
        text: Command line or prompt fragment to inspect.

    Returns:
        Signal rows compatible with :mod:`modules.loop.runtime_risk`.
    """
    lowered = str(text or "").lower()
    if not lowered:
        return []
    out: list[dict[str, Any]] = []
    try:
        rows = _conn().execute(
            "SELECT value_norm, indicator_type FROM ti_indicators WHERE active = 1 ORDER BY id LIMIT 20000"
        ).fetchall()
        for row in rows:
            value = str(row["value_norm"]).lower()
            if value and value in lowered:
                out.append(
                    {
                        "id": "active_ioc",
                        "reason": f"active {row['indicator_type']} indicator matched: {value[:80]}",
                        "level": "high",
                        "weight": 0.8,
                        "confidence": 0.9,
                    }
                )
                if len(out) >= 5:
                    break
        for row in _conn().execute("SELECT id, rule_type, name, body FROM ti_rules WHERE status = 'active' LIMIT 500").fetchall():
            for literal in _rule_literals(str(row["rule_type"]), str(row["body"])):
                if literal in lowered:
                    out.append(
                        {
                            "id": "active_rule",
                            "reason": f"active rule {row['name'][:80]} matched",
                            "level": "high",
                            "weight": 0.75,
                            "confidence": 0.85,
                        }
                    )
                    break
    except Exception:
        return out
    return out[:10]


__all__ = [
    "FORMATS",
    "TRUST_LEVELS",
    "approve_rule",
    "get_rule",
    "ensure_default_feed",
    "import_content",
    "import_indicators",
    "import_stix",
    "list_imports",
    "list_stix_objects",
    "sync_feed_documents",
    "list_feeds",
    "list_indicators",
    "list_rules",
    "normalize_indicator",
    "quarantine_rows",
    "register_feed",
    "revise_rule",
    "rollback_rule",
    "signals_for_text",
    "sync_runs",
]
