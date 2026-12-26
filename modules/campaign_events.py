"""Durable campaign event catalog and matcher over the SQLite event spine.

Runtime truth lives in SQLite (``sessions/db/loop_state.db``):
``campaign_events`` is the catalog and ``engine_events`` (owned by
:mod:`modules.loop.event_store`) is the durable mirror of every
``OutcomeBus`` outcome. The YAML document ``config/campaign_events.yaml``
is only a declarative seed that materializes the catalog and the
``event`` trigger templates; operators can disable catalog rows at
runtime without losing seeds.

Contract:
    - One emission path: callers publish through :mod:`modules.outcome_bus`
      and the existing ``loop_state`` sink persists to SQLite; this module
      never keeps a second log.
    - Matching is pure over the engine event row (payload + metadata).
    - Seeding is idempotent and never re-enables an operator-disabled
      event or re-adds a removed trigger.
    - Every public function is best-effort and never raises into a loop
      round.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from modules.loop import state_db

log = logging.getLogger("campaign_events")

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config" / "campaign_events.yaml"
SCHEMA_TOKEN = "campaign_events"
ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
VALID_ACTION = ("fact", "hint", "intent")
MAX_SCAN_ROWS = 500
MAX_MATCHES = 12
MAX_META_KEYS = 24
MAX_META_VALUE_CHARS = 400
MAX_DESCRIBE_CHARS = 1200

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS campaign_events (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL DEFAULT 'medium',
    match TEXT NOT NULL DEFAULT '{}',
    trigger_agent TEXT NOT NULL DEFAULT '',
    trigger_message TEXT NOT NULL DEFAULT '',
    trigger_tools TEXT NOT NULL DEFAULT '[]',
    trigger_action TEXT NOT NULL DEFAULT 'fact',
    window_sec REAL NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'yaml'
);
CREATE INDEX IF NOT EXISTS idx_campaign_events_kind ON campaign_events(kind);
"""

_WRITE_LOCK = threading.RLock()


def _conn() -> sqlite3.Connection:
    """Return the shared loop database connection with the catalog schema."""
    return state_db.ensure_schema(SCHEMA_SQL, SCHEMA_TOKEN)


def _begin(conn: sqlite3.Connection) -> None:
    """Start an immediate write transaction on the shared connection."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")


def _load_yaml(path: Path | str | None = None) -> dict:
    """Read the campaign event catalog YAML, returning an empty mapping on failure."""
    target = Path(path) if path else CONFIG_PATH
    try:
        import yaml

        if not target.is_file() or target.stat().st_size > 2_000_000:
            return {}
        document = yaml.safe_load(target.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        log.debug("campaign events YAML unavailable: %s", exc)
        return {}
    return document if isinstance(document, dict) else {}


def _coerce_float(value: object, default: float = 0.0) -> float:
    """Coerce a numeric seed field to a non-negative float."""
    if isinstance(value, bool):
        return default
    try:
        return max(0.0, float(value if value is not None else default))
    except (TypeError, ValueError):
        return default


def _coerce_tools(raw: object) -> list[str]:
    """Normalize a tool allowlist seed to a bounded list of names."""
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(name).strip() for name in raw if str(name).strip()][:20]


def validate_events(raw: object) -> list[str]:
    """Validate the ``events`` section of the campaign events YAML.

    Args:
        raw: Raw section value (expected: list of mappings).

    Returns:
        Human-readable errors; an empty list means the section is valid.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        return ["events must be a list"]
    errors: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            errors.append(f"event #{index} must be a mapping")
            continue
        event_id = str(entry.get("id", "") or "").strip()
        if not event_id or not ID_PATTERN.match(event_id):
            errors.append(f"event #{index} has an invalid id {entry.get('id')!r}")
        elif event_id in seen:
            errors.append(f"event #{index} duplicates id {event_id!r}")
        else:
            seen.add(event_id)
        kind = entry.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            errors.append(f"event #{index} requires a string kind")
        match = entry.get("match", {})
        if match is not None and not isinstance(match, dict):
            errors.append(f"event #{index} match must be a mapping")
        trigger = entry.get("trigger", {})
        if trigger is not None and not isinstance(trigger, dict):
            errors.append(f"event #{index} trigger must be a mapping")
        elif isinstance(trigger, dict):
            action = trigger.get("action")
            if action is not None and str(action) not in VALID_ACTION:
                errors.append(f"event #{index} trigger action must be fact|hint|intent")
            tools = trigger.get("tools")
            if tools is not None and not isinstance(tools, (list, str)):
                errors.append(f"event #{index} trigger tools must be a list or string")
            if trigger.get("window_sec") is not None and isinstance(trigger.get("window_sec"), bool):
                errors.append(f"event #{index} trigger window_sec must be numeric")
    return errors


def event_seeds(raw: object) -> list[dict]:
    """Normalize validated catalog rows into seed dicts.

    Args:
        raw: Raw ``events`` section value.

    Returns:
        Normalized event mappings; invalid rows are dropped with a warning.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        event_id = str(entry.get("id", "") or "").strip()
        kind = str(entry.get("kind", "") or "").strip()
        if not event_id or not ID_PATTERN.match(event_id) or not kind:
            log.warning("campaign event #%s dropped: invalid id or kind", index)
            continue
        if event_id in seen:
            continue
        seen.add(event_id)
        match = entry.get("match") or {}
        if not isinstance(match, dict):
            match = {}
        trigger = entry.get("trigger") or {}
        if not isinstance(trigger, dict):
            trigger = {}
        action = str(trigger.get("action", "") or "fact").strip().lower()
        if action not in VALID_ACTION:
            action = "fact"
        out.append(
            {
                "id": event_id,
                "kind": kind[:64],
                "description": str(entry.get("description", "") or "")[:400],
                "severity": str(entry.get("severity", "") or "medium")[:32],
                "match": match,
                "trigger": {
                    "agent": str(trigger.get("agent", "") or "")[:80],
                    "message": str(trigger.get("message", "") or "")[:2000],
                    "tools": _coerce_tools(trigger.get("tools")),
                    "action": action,
                    "window_sec": _coerce_float(trigger.get("window_sec"), 0.0),
                },
                "enabled": bool(entry.get("enabled", True)),
            }
        )
    return out


def seed_events(path: Path | str | None = None) -> dict:
    """Materialize the YAML catalog into SQLite without losing runtime toggles.

    Args:
        path: Optional catalog YAML path override.

    Returns:
        ``{added, updated, total}`` counters.
    """
    rows = event_seeds(_load_yaml(path).get("events"))
    conn = _conn()
    added = 0
    updated = 0
    with _WRITE_LOCK:
        _begin(conn)
        try:
            for row in rows:
                trigger = row["trigger"]
                existing = conn.execute("SELECT enabled FROM campaign_events WHERE id = ?", (row["id"],)).fetchone()
                values = (
                    row["kind"],
                    row["description"],
                    row["severity"],
                    json.dumps(row["match"], ensure_ascii=False, default=str),
                    trigger["agent"],
                    trigger["message"],
                    json.dumps(trigger["tools"], ensure_ascii=False),
                    trigger["action"],
                    float(trigger["window_sec"]),
                )
                if existing is None:
                    conn.execute(
                        "INSERT INTO campaign_events (kind, description, severity, match, trigger_agent,"
                        " trigger_message, trigger_tools, trigger_action, window_sec, enabled, source, id)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (*values, 1 if row["enabled"] else 0, "yaml", row["id"]),
                    )
                    added += 1
                else:
                    conn.execute(
                        "UPDATE campaign_events SET kind=?, description=?, severity=?, match=?, trigger_agent=?,"
                        " trigger_message=?, trigger_tools=?, trigger_action=?, window_sec=? WHERE id=?",
                        (*values, row["id"]),
                    )
                    updated += 1
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"added": added, "updated": updated, "total": len(rows)}


def _row_to_event(row: sqlite3.Row | dict) -> dict:
    """Decode one catalog row from SQLite into its API mapping."""
    item = dict(row)
    match: dict[str, Any] = {}
    tools: list[str] = []
    try:
        decoded = json.loads(item.get("match") or "{}")
        match = decoded if isinstance(decoded, dict) else {}
    except Exception:
        match = {}
    try:
        decoded_tools = json.loads(item.get("trigger_tools") or "[]")
        tools = [str(name) for name in decoded_tools] if isinstance(decoded_tools, list) else []
    except Exception:
        tools = []
    window = float(item.get("window_sec", 0.0) or 0.0)
    return {
        "id": str(item.get("id", "") or ""),
        "kind": str(item.get("kind", "") or ""),
        "description": str(item.get("description", "") or ""),
        "severity": str(item.get("severity", "") or "medium"),
        "match": match,
        "trigger": {
            "agent": str(item.get("trigger_agent", "") or ""),
            "message": str(item.get("trigger_message", "") or ""),
            "tools": tools,
            "action": str(item.get("trigger_action", "") or "fact"),
            "window_sec": window,
        },
        "window_sec": window,
        "enabled": bool(item.get("enabled", 1)),
        "source": str(item.get("source", "") or "yaml"),
    }


def get_event(event_id: str) -> dict | None:
    """Return one catalog event by id, or ``None`` when unknown."""
    key = str(event_id or "").strip()
    if not key:
        return None
    row = _conn().execute("SELECT * FROM campaign_events WHERE id = ?", (key,)).fetchone()
    return _row_to_event(row) if row is not None else None


def list_events() -> list[dict]:
    """Return the whole catalog ordered by id."""
    rows = _conn().execute("SELECT * FROM campaign_events ORDER BY id").fetchall()
    return [_row_to_event(row) for row in rows]


def set_enabled(event_id: str, enabled: bool) -> bool:
    """Toggle one catalog event's enabled state in SQLite.

    Args:
        event_id: Catalog event id.
        enabled: Desired enabled state.

    Returns:
        ``True`` when a catalog row changed.
    """
    key = str(event_id or "").strip()
    if not key:
        return False
    conn = _conn()
    with _WRITE_LOCK:
        _begin(conn)
        try:
            cursor = conn.execute(
                "UPDATE campaign_events SET enabled = ?, source = 'operator' WHERE id = ? AND enabled != ?",
                (1 if enabled else 0, key, 1 if enabled else 0),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return int(cursor.rowcount or 0) > 0


def event_trigger_seeds(rows: list[dict] | None = None) -> list[dict]:
    """Build ``event`` trigger seeds for enabled catalog rows with a template."""
    seeds: list[dict] = []
    for row in rows if rows is not None else list_events():
        if not row.get("enabled", True):
            continue
        trigger = row.get("trigger") or {}
        if not trigger.get("agent") and not trigger.get("message"):
            continue
        seed: dict[str, Any] = {
            "kind": "event",
            "arg": row["id"],
            "enabled": True,
        }
        for field in ("agent", "message", "action"):
            if trigger.get(field):
                seed[field] = trigger[field]
        if trigger.get("tools"):
            seed["tools"] = list(trigger["tools"])
        seeds.append(seed)
    return seeds


def seed_store(store=None, path: Path | str | None = None) -> dict:
    """Seed catalog rows and their ``event`` triggers into the loop store.

    Args:
        store: Existing ``TriggerStore``; a global one is created when omitted.
        path: Optional catalog YAML path override.

    Returns:
        Catalog seed counters plus ``triggers_added``.
    """
    stats = seed_events(path=path)
    if store is None:
        from modules.loop_triggers import TriggerStore

        store = TriggerStore("")
    seeds = event_trigger_seeds(list_events())
    added = store.upsert_defaults(seeds) if seeds else []
    return {**stats, "triggers_added": len(added)}


def _as_list(value: object) -> list[Any]:
    """Return a value as a list for any-of comparisons."""
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _equal(actual: object, expected: object) -> bool:
    """Compare two filter values with boolean/numeric/string coercion."""
    if actual is None:
        return False
    if isinstance(expected, bool):
        if isinstance(actual, str):
            return actual.strip().lower() in ("1", "true", "yes", "on") if expected else actual.strip().lower() in ("0", "false", "no", "off", "")
        return bool(actual) is expected
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return float(actual) == float(expected)
        except (TypeError, ValueError):
            return False
    return str(actual) == str(expected)


def _compare(actual: object, expected: object) -> bool:
    """Evaluate one filter predicate against the observed value.

    A list value is any-of. A mapping value supports the ``in``,
    ``not_in``, ``ne``, ``prefix`` and ``contains`` operators.
    """
    if isinstance(expected, dict):
        for op, operand in expected.items():
            if op == "in" and not any(_equal(actual, item) for item in _as_list(operand)):
                return False
            if op == "not_in" and any(_equal(actual, item) for item in _as_list(operand)):
                return False
            if op == "ne" and _equal(actual, operand):
                return False
            if op == "eq" and not _equal(actual, operand):
                return False
            if op == "prefix" and not any(str(actual or "").startswith(str(item)) for item in _as_list(operand)):
                return False
            if op == "contains" and not any(str(item) in str(actual or "") for item in _as_list(operand)):
                return False
            if op == "exists" and (actual is not None) is not bool(operand):
                return False
        return True
    if isinstance(expected, (list, tuple, set)):
        return any(_compare(actual, item) for item in expected)
    return _equal(actual, expected)


def _lookup(key: str, row: dict, payload: dict, meta: dict) -> object:
    """Resolve a filter key from metadata, payload or the row envelope."""
    if key in meta:
        return meta[key]
    if key == "gym" and "gym_id" in meta:
        return meta["gym_id"]
    if key in payload:
        return payload[key]
    if key in row:
        return row[key]
    return None


def matches(filter_obj: object, row: dict) -> bool:
    """Return whether one engine event row satisfies a catalog filter.

    Args:
        filter_obj: Catalog ``match`` mapping (all keys must match).
        row: Engine event row with decoded ``payload`` mapping.

    Returns:
        ``True`` when every predicate matches or the filter is empty.
    """
    if not isinstance(filter_obj, dict) or not filter_obj:
        return True
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    for key, expected in filter_obj.items():
        if key == "meta":
            if isinstance(expected, dict):
                for meta_key, meta_value in expected.items():
                    if not _compare(meta.get(meta_key), meta_value):
                        return False
                continue
            if not _compare(meta, expected):
                return False
            continue
        if key in ("chain_prefix", "chain_suffix"):
            chain = str(meta.get("chain", payload.get("chain", "")) or "")
            checker = chain.startswith if key == "chain_prefix" else chain.endswith
            if not any(checker(str(item)) for item in _as_list(expected)):
                return False
            continue
        if not _compare(_lookup(key, row, payload, meta), expected):
            return False
    return True


def _bounded_meta(meta: object) -> dict:
    """Bound metadata values so one event never bloats a trigger payload."""
    if not isinstance(meta, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in list(meta.items())[:MAX_META_KEYS]:
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[str(key)] = value if not isinstance(value, str) else value[:MAX_META_VALUE_CHARS]
        elif isinstance(value, (list, tuple)):
            out[str(key)] = [
                item if not isinstance(item, str) else item[:120]
                for item in list(value)[:8]
            ]
        else:
            try:
                out[str(key)] = json.dumps(value, default=str)[:MAX_META_VALUE_CHARS]
            except Exception:
                out[str(key)] = str(value)[:MAX_META_VALUE_CHARS]
    return out


def compact_event(row: dict) -> dict:
    """Return the bounded event view persisted into a fired trigger row."""
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    return {
        "id": int(row.get("id", 0) or 0),
        "ts": float(row.get("ts", 0.0) or 0.0),
        "kind": str(row.get("kind", "") or ""),
        "severity": str(row.get("severity", "") or ""),
        "host": str(row.get("host", "") or ""),
        "target": str(row.get("target", "") or ""),
        "source": str(payload.get("source", "") or ""),
        "title": str(row.get("title", "") or "")[:200],
        "description": str(payload.get("description", "") or "")[:300],
        "success": bool(payload.get("success", False)),
        "command": str(payload.get("command", "") or "")[:300],
        "metadata": _bounded_meta(payload.get("metadata")),
    }


def read_matches(
    event_id: str,
    after_id: int = 0,
    *,
    window_sec: float = 0.0,
    fired: object = None,
    now: float | None = None,
    limit: int = MAX_SCAN_ROWS,
) -> dict:
    """Read engine events newer than ``after_id`` that match one catalog event.

    Args:
        event_id: Catalog event id; an unknown id falls back to matching
            an engine event kind of the same name with no filter.
        after_id: Exclusive engine event row watermark.
        window_sec: Repeat suppression window per event digest.
        fired: Mapping ``{digest: last_fired_epoch}`` held by the trigger.
        now: Clock override (tests).
        limit: Maximum engine rows scanned per call.

    Returns:
        ``{matches, watermark, fired}`` where ``watermark`` advances past
        every scanned row so a disabled or filtered event is never
        rescanned.
    """
    key = str(event_id or "").strip()
    after = max(0, int(after_id or 0))
    if not key:
        return {"matches": [], "watermark": after, "fired": {}}
    catalog = get_event(key)
    kind = str((catalog or {}).get("kind", "") or "") or key
    filter_obj = (catalog or {}).get("match") or {}
    effective_window = float(window_sec or 0.0)
    if effective_window <= 0.0 and catalog:
        effective_window = float(catalog.get("window_sec", 0.0) or 0.0)
    stamp = float(now if now is not None else time.time())
    fresh: dict[str, float] = {}
    if isinstance(fired, dict):
        for digest, seen_at in fired.items():
            try:
                seen_float = float(seen_at)
            except (TypeError, ValueError):
                continue
            if effective_window > 0 and stamp - seen_float >= effective_window:
                continue
            fresh[str(digest)] = seen_float
    rows = _conn().execute(
        "SELECT id, ts, kind, severity, host, target, task_id, worker, title, digest, payload"
        " FROM engine_events WHERE id > ? AND kind = ? ORDER BY id ASC LIMIT ?",
        (after, kind, max(1, min(MAX_SCAN_ROWS, int(limit or MAX_SCAN_ROWS)))),
    ).fetchall()
    watermark = after
    out: list[dict] = []
    for raw in rows:
        row = dict(raw)
        try:
            decoded = json.loads(row.get("payload") or "{}")
            row["payload"] = decoded if isinstance(decoded, dict) else {}
        except Exception:
            row["payload"] = {}
        watermark = max(watermark, int(row.get("id", 0) or 0))
        if catalog is not None and not catalog.get("enabled", True):
            continue
        if not matches(filter_obj, row):
            continue
        digest = str(row.get("digest", "") or "") or f"{row.get('kind', '')}:{row.get('title', '')}"
        if effective_window > 0 and digest in fresh:
            continue
        fresh[digest] = stamp
        out.append(compact_event(row))
        if len(out) >= MAX_MATCHES:
            break
    return {"matches": out, "watermark": watermark, "fired": fresh}


def describe(matches_rows: list[dict], limit: int = 4) -> str:
    """Render matched events as a bounded prompt-ready details block."""
    lines: list[str] = []
    for row in (matches_rows or [])[: max(1, int(limit))]:
        meta = row.get("metadata") or {}
        bits = [f"[{row.get('kind', 'event')}#{row.get('id', 0)}] {row.get('title', '')}"]
        for key in ("chain", "step_id", "phase", "status", "gym_id", "scenario", "run_id"):
            if meta.get(key):
                bits.append(f"{key}={meta[key]}")
        if meta.get("fallback_failed"):
            bits.append("fallback_failed=true")
        if meta.get("failure_classes"):
            bits.append(f"failure_classes={meta['failure_classes']}")
        if row.get("description"):
            bits.append(str(row["description"]))
        lines.append(" ".join(str(part) for part in bits))
    return " | ".join(lines)[:MAX_DESCRIBE_CHARS]


def publish_event(
    *,
    kind: str,
    title: str,
    description: str = "",
    target: str = "",
    host: str = "",
    task_id: str = "",
    severity: str = "medium",
    success: bool = False,
    source: str = "campaign_events",
    command: str = "",
    output: str = "",
    artifacts: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, bool]:
    """Publish one campaign event through the single ``OutcomeBus`` path.

    Returns:
        Per-sink delivery statuses (empty mapping on failure).
    """
    try:
        from modules.outcome_bus import OutcomeEvent, record

        return record(
            OutcomeEvent(
                kind=str(kind or "campaign_event"),
                title=str(title or "")[:120],
                description=str(description or "")[:300],
                target=str(target or ""),
                host=str(host or ""),
                task_id=str(task_id or ""),
                severity=str(severity or "medium"),
                success=bool(success),
                source=str(source or "campaign_events"),
                command=str(command or "")[:500],
                output=str(output or ""),
                artifacts=list(artifacts or []),
                metadata=dict(metadata or {}),
            )
        )
    except Exception as exc:
        log.debug("campaign event publish failed: %s", exc)
        return {}


def recent_events(kind: str = "", limit: int = 20) -> list[dict]:
    """Return recent compact engine events newest-first for LLM navigation."""
    try:
        rows = _conn().execute(
            "SELECT id, ts, kind, severity, host, target, task_id, worker, title, digest, payload"
            " FROM engine_events" + (" WHERE kind = ?" if kind else "") + " ORDER BY id DESC LIMIT ?",
            ((kind, max(1, min(200, int(limit or 20)))) if kind else (max(1, min(200, int(limit or 20))),)),
        ).fetchall()
    except Exception:
        return []
    out: list[dict] = []
    for raw in rows:
        row = dict(raw)
        try:
            decoded = json.loads(row.get("payload") or "{}")
            row["payload"] = decoded if isinstance(decoded, dict) else {}
        except Exception:
            row["payload"] = {}
        out.append(compact_event(row))
    return out


__all__ = [
    "CONFIG_PATH",
    "SCHEMA_SQL",
    "compact_event",
    "describe",
    "event_seeds",
    "event_trigger_seeds",
    "get_event",
    "list_events",
    "matches",
    "publish_event",
    "read_matches",
    "recent_events",
    "seed_events",
    "seed_store",
    "set_enabled",
    "validate_events",
]
