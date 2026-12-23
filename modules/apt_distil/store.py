"""SQLite experience ledger for apt_distil.

One row is one observed action attempt in one scenario/phase/EDR context.
Rows are append-only and idempotent per task/action/evidence key so terminal
hooks can be re-run safely. Statistics are computed on demand with SQL
aggregation; no model is loaded to read or write the ledger.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

ENV_DB = "LAZYOWN_APT_DISTIL_DB"
DB_RELATIVE = Path("sessions") / "apt_distil" / "experience.db"
OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"
OUTCOME_NEUTRAL = "neutral"
_OUTCOMES = frozenset({OUTCOME_SUCCESS, OUTCOME_FAILURE, OUTCOME_NEUTRAL})
MAX_ROWS = 50_000

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    task_id TEXT NOT NULL DEFAULT '',
    intent_id INTEGER NOT NULL DEFAULT 0,
    scenario_key TEXT NOT NULL,
    gym_id TEXT NOT NULL DEFAULT '',
    scenario TEXT NOT NULL DEFAULT '',
    edr_profile TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT '',
    action_kind TEXT NOT NULL DEFAULT '',
    action_id TEXT NOT NULL,
    outcome TEXT NOT NULL DEFAULT 'neutral',
    success INTEGER NOT NULL DEFAULT 0,
    detected INTEGER NOT NULL DEFAULT 0,
    detection_source TEXT NOT NULL DEFAULT '',
    wall_seconds REAL NOT NULL DEFAULT 0,
    commands INTEGER NOT NULL DEFAULT 0,
    steps INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    evidence_digest TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_attempts_scenario ON attempts(scenario_key);
CREATE INDEX IF NOT EXISTS idx_attempts_action ON attempts(scenario_key, action_kind, action_id);
CREATE INDEX IF NOT EXISTS idx_attempts_task ON attempts(task_id);
CREATE INDEX IF NOT EXISTS idx_attempts_edr ON attempts(edr_profile);
"""


def default_db_path() -> Path:
    """Return the experience database path, honouring the test override."""
    raw = str(os.environ.get(ENV_DB, "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    try:
        from modules import lazy_loop

        sessions = Path(lazy_loop.SESSIONS_DIR)
    except Exception:
        sessions = Path("sessions")
    return sessions / "apt_distil" / "experience.db"


def _connect(path: Path | str | None = None) -> sqlite3.Connection:
    target = Path(path) if path is not None else default_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.executescript(_SCHEMA_SQL)
    return conn


def _dedupe_key(row: Mapping[str, Any]) -> str:
    body = "|".join(
        [
            str(row.get("task_id", "") or ""),
            str(row.get("intent_id", 0) or 0),
            str(row.get("scenario_key", "") or ""),
            str(row.get("action_kind", "") or ""),
            str(row.get("action_id", "") or ""),
            str(row.get("outcome", "") or ""),
            str(row.get("detection_source", "") or ""),
            str(row.get("evidence_digest", "") or ""),
        ]
    )
    return hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    scenario_key = str(row.get("scenario_key", "") or "").strip()
    action_id = str(row.get("action_id", "") or "").strip()
    if not scenario_key or not action_id:
        raise ValueError("attempt requires scenario_key and action_id")
    outcome = str(row.get("outcome", "") or "").strip().lower()
    success = bool(row.get("success", outcome == OUTCOME_SUCCESS))
    if outcome not in _OUTCOMES:
        outcome = OUTCOME_SUCCESS if success else OUTCOME_FAILURE
    clean = {
        "ts": float(row.get("ts", time.time()) or time.time()),
        "task_id": str(row.get("task_id", "") or "")[:120],
        "intent_id": int(row.get("intent_id", 0) or 0),
        "scenario_key": scenario_key[:200],
        "gym_id": str(row.get("gym_id", "") or "")[:120],
        "scenario": str(row.get("scenario", "") or "")[:120],
        "edr_profile": str(row.get("edr_profile", "") or "")[:80],
        "phase": str(row.get("phase", "") or "")[:80],
        "action_kind": str(row.get("action_kind", "verb") or "verb")[:40],
        "action_id": action_id[:240],
        "outcome": outcome,
        "success": 1 if success else 0,
        "detected": 1 if bool(row.get("detected", False)) else 0,
        "detection_source": str(row.get("detection_source", "") or "")[:80],
        "wall_seconds": max(0.0, float(row.get("wall_seconds", 0.0) or 0.0)),
        "commands": max(0, int(row.get("commands", 0) or 0)),
        "steps": max(0, int(row.get("steps", 0) or 0)),
        "tokens": max(0, int(row.get("tokens", 0) or 0)),
        "evidence_digest": str(row.get("evidence_digest", "") or "")[:80],
        "metadata": json.dumps(dict(row.get("metadata") or {}), ensure_ascii=False, default=str),
    }
    clean["dedupe_key"] = _dedupe_key(clean)
    return clean


def record_attempt(row: Mapping[str, Any], *, path: Path | str | None = None) -> bool:
    """Insert one attempt idempotently.

    Args:
        row: Attempt fields.
        path: Database path override.

    Returns:
        True when a new row was inserted, False when it duplicated an existing key.
    """
    clean = _normalize_row(row)
    columns = (
        "ts",
        "dedupe_key",
        "task_id",
        "intent_id",
        "scenario_key",
        "gym_id",
        "scenario",
        "edr_profile",
        "phase",
        "action_kind",
        "action_id",
        "outcome",
        "success",
        "detected",
        "detection_source",
        "wall_seconds",
        "commands",
        "steps",
        "tokens",
        "evidence_digest",
        "metadata",
    )
    placeholders = ",".join("?" for _ in columns)
    sql = f"INSERT OR IGNORE INTO attempts ({','.join(columns)}) VALUES ({placeholders})"
    with _connect(path) as conn:
        cursor = conn.execute(sql, tuple(clean[column] for column in columns))
        return cursor.rowcount > 0


def record_attempts(rows: Iterable[Mapping[str, Any]], *, path: Path | str | None = None) -> int:
    """Insert a batch of attempts, returning the new row count."""
    inserted = 0
    for row in rows:
        try:
            if record_attempt(row, path=path):
                inserted += 1
        except (ValueError, TypeError, sqlite3.Error):
            continue
    return inserted


def _filters(scenario_key: str = "", task_id: str = "", edr_profile: str = "") -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if scenario_key:
        clauses.append("scenario_key = ?")
        params.append(scenario_key)
    if task_id:
        clauses.append("task_id = ?")
        params.append(task_id)
    if edr_profile:
        clauses.append("edr_profile = ?")
        params.append(edr_profile)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def _stat_row(row: Mapping[str, Any]) -> dict[str, Any]:
    row = dict(row)
    attempts = int(row.get("attempts", 0) or 0)
    successes = int(row.get("successes", 0) or 0)
    failures = int(row.get("failures", 0) or 0)
    detections = int(row.get("detections", 0) or 0)
    return {
        "scenario_key": str(row.get("scenario_key", "") or ""),
        "edr_profile": str(row.get("edr_profile", "") or ""),
        "phase": str(row.get("phase", "") or ""),
        "action_kind": str(row.get("action_kind", "") or ""),
        "action_id": str(row.get("action_id", "") or ""),
        "attempts": attempts,
        "successes": successes,
        "failures": failures,
        "detections": detections,
        "success_rate": round(successes / attempts, 4) if attempts else 0.0,
        "detection_rate": round(detections / attempts, 4) if attempts else 0.0,
        "avg_wall_seconds": round(float(row.get("avg_wall_seconds", 0.0) or 0.0), 2),
        "avg_commands": round(float(row.get("avg_commands", 0.0) or 0.0), 2),
        "avg_tokens": round(float(row.get("avg_tokens", 0.0) or 0.0), 2),
    }


def action_stats(
    scenario_key: str = "",
    *,
    task_id: str = "",
    edr_profile: str = "",
    action_kind: str = "",
    phase: str = "",
    path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return aggregated action statistics for the requested context."""
    where, params = _filters(scenario_key, task_id, edr_profile)
    if action_kind:
        where += " AND action_kind = ?" if where else " WHERE action_kind = ?"
        params.append(action_kind)
    if phase:
        where += " AND phase = ?" if where else " WHERE phase = ?"
        params.append(phase)
    sql = (
        "SELECT scenario_key, edr_profile, phase, action_kind, action_id, "  # nosec B608 - fixed SQL, bound filters
        "COUNT(*) AS attempts, SUM(success) AS successes, "
        "SUM(CASE WHEN success = 0 THEN 1 ELSE 0 END) AS failures, "
        "SUM(detected) AS detections, AVG(wall_seconds) AS avg_wall_seconds, "
        "AVG(commands) AS avg_commands, AVG(tokens) AS avg_tokens "
        "FROM attempts"
        f"{where} GROUP BY scenario_key, edr_profile, phase, action_kind, action_id "
        "ORDER BY attempts DESC, action_id ASC"
    )
    try:
        with _connect(path) as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
    except sqlite3.Error:
        return []
    return [_stat_row(row) for row in rows]


def scenario_summary(scenario_key: str = "", *, path: Path | str | None = None) -> dict[str, Any]:
    """Return totals and per-action rows for one scenario (or all)."""
    rows = action_stats(scenario_key, path=path)
    attempts = sum(row["attempts"] for row in rows)
    successes = sum(row["successes"] for row in rows)
    detections = sum(row["detections"] for row in rows)
    return {
        "scenario_key": scenario_key,
        "attempts": attempts,
        "successes": successes,
        "failures": sum(row["failures"] for row in rows),
        "detections": detections,
        "success_rate": round(successes / attempts, 4) if attempts else 0.0,
        "detection_rate": round(detections / attempts, 4) if attempts else 0.0,
        "actions": rows,
    }


def list_attempts(
    scenario_key: str = "",
    *,
    task_id: str = "",
    edr_profile: str = "",
    limit: int = 100,
    path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return recent attempt rows newest first."""
    where, params = _filters(scenario_key, task_id, edr_profile)
    limit = max(1, min(1000, int(limit or 100)))
    sql = f"SELECT * FROM attempts{where} ORDER BY id DESC LIMIT ?"  # nosec B608 - fixed SQL, bound filters
    params.append(limit)
    try:
        with _connect(path) as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
    except sqlite3.Error:
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["metadata"] = json.loads(item.get("metadata", "{}") or "{}")
        except json.JSONDecodeError:
            item["metadata"] = {}
        out.append(item)
    return out


def task_detections(task_id: str, *, path: Path | str | None = None) -> int:
    """Return how many detected attempts were recorded for one task."""
    try:
        with _connect(path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM attempts WHERE task_id = ? AND detected = 1",
                (str(task_id or ""),),
            ).fetchone()
            return int(row["count"] if row else 0)
    except sqlite3.Error:
        return 0


def task_attempt_count(task_id: str, *, path: Path | str | None = None) -> int:
    """Return stored attempt count for one task."""
    try:
        with _connect(path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM attempts WHERE task_id = ?",
                (str(task_id or ""),),
            ).fetchone()
            return int(row["count"] if row else 0)
    except sqlite3.Error:
        return 0


def clear(*, path: Path | str | None = None) -> int:
    """Delete every attempt row (operator reset); returns rows removed."""
    try:
        with _connect(path) as conn:
            cursor = conn.execute("DELETE FROM attempts")
            return int(cursor.rowcount or 0)
    except sqlite3.Error:
        return 0


def prune(max_rows: int = MAX_ROWS, *, path: Path | str | None = None) -> int:
    """Keep the newest ``max_rows`` rows; returns rows removed."""
    limit = max(100, int(max_rows or MAX_ROWS))
    try:
        with _connect(path) as conn:
            cursor = conn.execute(
                "DELETE FROM attempts WHERE id NOT IN (SELECT id FROM attempts ORDER BY id DESC LIMIT ?)",
                (limit,),
            )
            return int(cursor.rowcount or 0)
    except sqlite3.Error:
        return 0


__all__ = [
    "DB_RELATIVE",
    "ENV_DB",
    "MAX_ROWS",
    "OUTCOME_FAILURE",
    "OUTCOME_NEUTRAL",
    "OUTCOME_SUCCESS",
    "action_stats",
    "clear",
    "default_db_path",
    "list_attempts",
    "prune",
    "record_attempt",
    "record_attempts",
    "scenario_summary",
    "task_attempt_count",
    "task_detections",
]
