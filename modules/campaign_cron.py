"""Persistent campaign cron: scheduled commands, chains and loop tasks.

One SQLite source of truth (``sessions/db/loop_state.db``) holds the jobs
(``campaign_cron``) and their execution history (``campaign_cron_runs``), so
a schedule survives restarts, is claimable from multiple processes and is
usable both from the autonomous loop (engine round stage) and outside it
(``skills/lazyown_daemon.py`` role plus the optional apscheduler ticker).

Contract:
    - Schedules are ``HH:MM`` (legacy daily), 5-field crontab ``m h dom mon
      dow`` or ``every:<seconds>``; parsing is pure and stdlib-only so the
      module never depends on apscheduler to validate or compute due times.
    - A due job is claimed atomically (compare-and-swap on ``next_run``)
      before execution, so concurrent tickers never run it twice.
    - Job kinds: ``command`` (LazyOwn shell command), ``chain`` (YAML chain
      run) and ``task`` (create a loop task for the engine/swarm).
    - A job is executed inside a bounded try/except; a failing job never
      raises into the loop round or daemon loop.
    - Legacy MCP cron entries (``sessions/crons/scheduled.json``) are
      imported once into the table; the table is the truth afterwards.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from modules.loop import state_db

log = logging.getLogger("campaign_cron")

BASE_DIR = Path(__file__).resolve().parent.parent
LEGACY_MCP_CRON_FILE = BASE_DIR / "sessions" / "crons" / "scheduled.json"
SCHEMA_TOKEN = "campaign_cron"
JOB_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
VALID_KINDS = ("command", "chain", "task")
VALID_MISFIRE = ("skip", "run_once")
MISFIRE_SKIP_PERIODS = 2
MAX_RUN_ROWS = 2000
DEFAULT_TIMEOUT_SEC = 300.0
MAX_PAYLOAD_CHARS = 4000
SEVEN_FIELDS_ERROR = "schedule must be HH:MM, 'every:<seconds>' or a 5-field crontab expression"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS campaign_cron (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    schedule TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'command',
    payload TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run REAL NOT NULL DEFAULT 0,
    last_run REAL NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL DEFAULT '',
    misfire TEXT NOT NULL DEFAULT 'skip',
    created_by TEXT NOT NULL DEFAULT 'operator',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_campaign_cron_due ON campaign_cron(enabled, next_run);
CREATE TABLE IF NOT EXISTS campaign_cron_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    status TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    duration_ms REAL NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_campaign_cron_runs_job ON campaign_cron_runs(name, id);
CREATE TABLE IF NOT EXISTS loop_store_meta (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""

_WRITE_LOCK = threading.RLock()
_SCHEDULER: _CronTicker | None = None
_SCHEDULER_LOCK = threading.Lock()
_SHELL: Any = None
_SHELL_LOCK = threading.Lock()

_CRON_FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _conn() -> sqlite3.Connection:
    """Return the shared loop database connection with the cron schema."""
    return state_db.ensure_schema(SCHEMA_SQL, SCHEMA_TOKEN)


def _begin(conn: sqlite3.Connection) -> None:
    """Start an immediate write transaction on the connection."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")


def _parse_field(text: str, low: int, high: int, *, allow_sunday_seven: bool = False) -> frozenset[int]:
    """Parse one crontab field into the set of matching integers.

    Args:
        text: Field text (``*``, lists, ranges and ``/step`` suffixes).
        low: Inclusive minimum value.
        high: Inclusive maximum value.
        allow_sunday_seven: Map day-of-week 7 to 0 (Sunday).

    Returns:
        Frozen set of allowed values.

    Raises:
        ValueError: Malformed field or value outside the range.
    """
    values: set[int] = set()
    raw = str(text or "").strip()
    if not raw:
        raise ValueError(SEVEN_FIELDS_ERROR)
    for part in raw.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty crontab field part in {raw!r}")
        step = 1
        if "/" in part:
            base, step_text = part.split("/", 1)
            try:
                step = int(step_text)
            except ValueError as exc:
                raise ValueError(f"invalid crontab step {step_text!r}") from exc
            if step <= 0:
                raise ValueError("crontab step must be positive")
        else:
            base = part
        if base == "*":
            start, end = low, high
        elif "-" in base:
            bounds = base.split("-", 1)
            try:
                start, end = int(bounds[0]), int(bounds[1])
            except ValueError as exc:
                raise ValueError(f"invalid crontab range {base!r}") from exc
        else:
            try:
                start = end = int(base)
            except ValueError as exc:
                raise ValueError(f"invalid crontab value {base!r}") from exc
        if start < low or end > high or start > end:
            raise ValueError(f"crontab value out of range {low}-{high}: {part!r}")
        for value in range(start, end + 1, step):
            values.add(value)
    if allow_sunday_seven and 7 in values:
        values.discard(7)
        values.add(0)
    return frozenset(values)


def parse_schedule(schedule: str) -> dict[str, Any]:
    """Parse a schedule string into its canonical descriptor.

    Args:
        schedule: ``HH:MM``, ``every:<seconds>`` or 5-field crontab.

    Returns:
        ``{"type": "interval", "seconds": float}`` or
        ``{"type": "cron", "minute", "hour", "dom", "month", "dow"}``.

    Raises:
        ValueError: Unsupported or malformed schedule.
    """
    text = str(schedule or "").strip()
    if not text:
        raise ValueError(SEVEN_FIELDS_ERROR)
    lowered = text.lower()
    if lowered.startswith("every:"):
        raw_seconds = text.split(":", 1)[1].strip().rstrip("s")
        try:
            seconds = float(raw_seconds)
        except ValueError as exc:
            raise ValueError("every:<seconds> requires a numeric interval") from exc
        if seconds < 1.0:
            raise ValueError("interval must be at least 1 second")
        return {"type": "interval", "seconds": seconds}
    if re.match(r"^\d{1,2}:\d{2}$", text):
        hour_text, minute_text = text.split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("HH:MM time out of range")
        text = f"{minute} {hour} * * *"
    fields = text.split()
    if len(fields) != 5:
        raise ValueError(SEVEN_FIELDS_ERROR)
    minute = _parse_field(fields[0], *_CRON_FIELD_RANGES[0])
    hour = _parse_field(fields[1], *_CRON_FIELD_RANGES[1])
    dom = _parse_field(fields[2], *_CRON_FIELD_RANGES[2])
    month = _parse_field(fields[3], *_CRON_FIELD_RANGES[3])
    dow = _parse_field(fields[4], *_CRON_FIELD_RANGES[4], allow_sunday_seven=True)
    return {"type": "cron", "minute": minute, "hour": hour, "dom": dom, "month": month, "dow": dow}


def _cron_day_matches(spec: dict[str, Any], dt: datetime) -> bool:
    """Return whether the date matches the day-of-month/day-of-week fields."""
    dom_restricted = spec["dom"] != frozenset(range(1, 32))
    dow_restricted = spec["dow"] != frozenset(range(0, 7))
    dom_ok = dt.day in spec["dom"]
    cron_dow = (dt.weekday() + 1) % 7
    dow_ok = cron_dow in spec["dow"]
    if dom_restricted and dow_restricted:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def next_run_for(schedule: str, after_ts: float | None = None) -> float:
    """Compute the next fire epoch strictly after ``after_ts``.

    Args:
        schedule: Schedule string accepted by :func:`parse_schedule`.
        after_ts: Reference epoch seconds (defaults to now).

    Returns:
        Next fire epoch seconds.

    Raises:
        ValueError: Malformed schedule or no fire within five years.
    """
    spec = parse_schedule(schedule)
    base = float(after_ts if after_ts is not None else time.time())
    if spec["type"] == "interval":
        return base + float(spec["seconds"])
    dt = (datetime.fromtimestamp(base) + timedelta(minutes=1)).replace(second=0, microsecond=0)
    limit = dt + timedelta(days=366 * 5)
    while dt <= limit:
        if dt.month not in spec["month"]:
            if dt.month == 12:
                dt = dt.replace(year=dt.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                dt = dt.replace(month=dt.month + 1, day=1, hour=0, minute=0)
            continue
        if not _cron_day_matches(spec, dt):
            dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if dt.hour not in spec["hour"]:
            dt = (dt + timedelta(hours=1)).replace(minute=0)
            continue
        if dt.minute in spec["minute"]:
            return dt.timestamp()
        dt += timedelta(minutes=1)
    raise ValueError(f"schedule has no upcoming run: {schedule!r}")


def _decode_row(row: sqlite3.Row | dict) -> dict[str, Any]:
    """Decode one campaign_cron row into its public mapping."""
    item = dict(row)
    payload: dict[str, Any] = {}
    try:
        decoded = json.loads(item.get("payload") or "{}")
        payload = decoded if isinstance(decoded, dict) else {}
    except Exception:
        payload = {}
    return {
        "id": int(item.get("id", 0) or 0),
        "name": str(item.get("name", "") or ""),
        "schedule": str(item.get("schedule", "") or ""),
        "kind": str(item.get("kind", "") or "command"),
        "payload": payload,
        "enabled": bool(item.get("enabled", 1)),
        "next_run": float(item.get("next_run", 0.0) or 0.0),
        "last_run": float(item.get("last_run", 0.0) or 0.0),
        "last_status": str(item.get("last_status", "") or ""),
        "misfire": str(item.get("misfire", "") or "skip"),
        "created_by": str(item.get("created_by", "") or "operator"),
        "created_at": float(item.get("created_at", 0.0) or 0.0),
        "updated_at": float(item.get("updated_at", 0.0) or 0.0),
    }


def _legacy_import(conn: sqlite3.Connection) -> None:
    """Import legacy MCP cron entries once into the SQLite table."""
    marker = "legacy_cron_imported"
    if conn.execute("SELECT 1 FROM loop_store_meta WHERE name = ?", (marker,)).fetchone():
        return
    entries: list[dict] = []
    try:
        if LEGACY_MCP_CRON_FILE.is_file():
            raw = json.loads(LEGACY_MCP_CRON_FILE.read_text(encoding="utf-8", errors="replace"))
            entries = [entry for entry in raw if isinstance(entry, dict)] if isinstance(raw, list) else []
    except Exception as exc:
        log.debug("legacy cron import skipped: %s", exc)
        entries = []
    now = time.time()
    imported = 0
    for entry in entries:
        cron_time = str(entry.get("time", "") or "").strip()
        command = str(entry.get("command", "") or "").strip()
        args = str(entry.get("args", "") or "").strip()
        if not cron_time or not command:
            continue
        line = f"{command} {args}".strip()
        name = f"legacy-{str(entry.get('id', '') or imported)[:40]}"
        try:
            next_run = next_run_for(cron_time, now)
            conn.execute(
                "INSERT OR IGNORE INTO campaign_cron (name, schedule, kind, payload, enabled, next_run,"
                " misfire, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    name,
                    cron_time,
                    "command",
                    json.dumps({"command": line}, ensure_ascii=False),
                    1,
                    next_run,
                    "skip",
                    "legacy-mcp",
                    now,
                    now,
                ),
            )
            imported += 1
        except Exception:
            continue
    conn.execute("INSERT OR REPLACE INTO loop_store_meta (name, value) VALUES (?, ?)", (marker, str(imported)))
    conn.commit()


def _validate_payload(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and bound one job payload by kind."""
    data = dict(payload or {})
    if kind == "command":
        command = str(data.get("command", "") or "").strip()
        if not command:
            raise ValueError("command job requires a non-empty command")
        data = {"command": command[:2000]}
    elif kind == "chain":
        chain = str(data.get("chain", "") or "").strip()
        if not chain:
            raise ValueError("chain job requires a non-empty chain name")
        variables = data.get("vars") or {}
        if not isinstance(variables, dict):
            raise ValueError("chain job vars must be an object")
        data = {
            "chain": chain[:120],
            "target": str(data.get("target", "") or "")[:255],
            "vars": {str(k)[:80]: str(v)[:300] for k, v in list(variables.items())[:20]},
        }
    elif kind == "task":
        goal = str(data.get("goal", "") or "").strip()
        if not goal:
            raise ValueError("task job requires a non-empty goal")
        data = {"goal": goal[:500], "description": str(data.get("description", "") or "")[:500]}
    else:
        raise ValueError(f"kind must be one of {VALID_KINDS}")
    return data


def add_job(
    name: str,
    schedule: str,
    *,
    kind: str = "command",
    payload: dict[str, Any] | None = None,
    enabled: bool = True,
    misfire: str = "skip",
    created_by: str = "operator",
    now: float | None = None,
) -> dict[str, Any]:
    """Create or update one persistent cron job.

    Args:
        name: Unique job name (letters, digits, ``_.:-``).
        schedule: ``HH:MM``, ``every:<seconds>`` or 5-field crontab.
        kind: ``command``, ``chain`` or ``task``.
        payload: Job-specific arguments (command/chain dict/goal).
        enabled: Whether the job may fire.
        misfire: ``skip`` (advance past missed runs) or ``run_once``.
        created_by: Actor label (operator, worker, task id).
        now: Clock override (tests).

    Returns:
        The stored job mapping.

    Raises:
        ValueError: Invalid name, schedule, kind or payload.
    """
    key = str(name or "").strip()
    if not key or not JOB_NAME_RE.match(key):
        raise ValueError("job name must be 1-80 chars of letters, digits, _ . : -")
    kind_value = str(kind or "command").strip().lower()
    if kind_value not in VALID_KINDS:
        raise ValueError(f"kind must be one of {VALID_KINDS}")
    misfire_value = str(misfire or "skip").strip().lower()
    if misfire_value not in VALID_MISFIRE:
        raise ValueError(f"misfire must be one of {VALID_MISFIRE}")
    schedule_text = str(schedule or "").strip()
    stamp = float(now if now is not None else time.time())
    next_run = next_run_for(schedule_text, stamp) if enabled else 0.0
    data = _validate_payload(kind_value, payload or {})
    encoded = json.dumps(data, ensure_ascii=False)
    if len(encoded) > MAX_PAYLOAD_CHARS:
        raise ValueError("job payload is too large")
    conn = _conn()
    with _WRITE_LOCK:
        _begin(conn)
        try:
            _legacy_import(conn)
            conn.execute(
                "INSERT INTO campaign_cron (name, schedule, kind, payload, enabled, next_run,"
                " last_run, last_status, misfire, created_by, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,0,'',?,?,?,?)"
                " ON CONFLICT(name) DO UPDATE SET schedule=excluded.schedule, kind=excluded.kind,"
                " payload=excluded.payload, enabled=excluded.enabled, next_run=excluded.next_run,"
                " misfire=excluded.misfire, created_by=excluded.created_by, updated_at=excluded.updated_at",
                (
                    key,
                    schedule_text,
                    kind_value,
                    encoded,
                    1 if enabled else 0,
                    next_run,
                    misfire_value,
                    str(created_by or "operator")[:80],
                    stamp,
                    stamp,
                ),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    job = get_job(key)
    if job is None:
        raise ValueError("job could not be stored")
    return job


def get_job(name: str) -> dict[str, Any] | None:
    """Return one job by name, or ``None`` when absent."""
    key = str(name or "").strip()
    if not key:
        return None
    conn = _conn()
    _legacy_import(conn)
    row = conn.execute("SELECT * FROM campaign_cron WHERE name = ?", (key,)).fetchone()
    return _decode_row(row) if row is not None else None


def list_jobs(enabled_only: bool = False) -> list[dict[str, Any]]:
    """Return every stored job ordered by next run then name."""
    conn = _conn()
    _legacy_import(conn)
    sql = "SELECT * FROM campaign_cron"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY CASE WHEN next_run > 0 THEN next_run ELSE 1e18 END, name"
    return [_decode_row(row) for row in conn.execute(sql).fetchall()]


def remove_job(name: str) -> bool:
    """Delete one job by name."""
    key = str(name or "").strip()
    if not key:
        return False
    conn = _conn()
    with _WRITE_LOCK:
        _begin(conn)
        try:
            cursor = conn.execute("DELETE FROM campaign_cron WHERE name = ?", (key,))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return int(cursor.rowcount or 0) > 0


def set_enabled(name: str, enabled: bool, *, now: float | None = None) -> bool:
    """Enable or disable one job, recomputing its next run when enabled."""
    key = str(name or "").strip()
    if not key:
        return False
    conn = _conn()
    stamp = float(now if now is not None else time.time())
    with _WRITE_LOCK:
        _begin(conn)
        try:
            row = conn.execute("SELECT * FROM campaign_cron WHERE name = ?", (key,)).fetchone()
            if row is None or bool(row["enabled"]) == bool(enabled):
                conn.commit()
                return False
            next_run = next_run_for(str(row["schedule"]), stamp) if enabled else 0.0
            conn.execute(
                "UPDATE campaign_cron SET enabled = ?, next_run = ?, updated_at = ? WHERE name = ?",
                (1 if enabled else 0, next_run, stamp, key),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return True


def record_run(
    job: dict[str, Any],
    status: str,
    detail: str = "",
    duration_ms: float = 0.0,
    *,
    now: float | None = None,
) -> int:
    """Append one execution row and bound the history table."""
    conn = _conn()
    stamp = float(now if now is not None else time.time())
    with _WRITE_LOCK:
        _begin(conn)
        try:
            cursor = conn.execute(
                "INSERT INTO campaign_cron_runs (job_id, name, ts, status, detail, duration_ms, created_by)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    int(job.get("id", 0) or 0),
                    str(job.get("name", "") or "")[:80],
                    stamp,
                    str(status or "")[:32],
                    str(detail or "")[:1000],
                    round(max(0.0, float(duration_ms or 0.0)), 2),
                    str(job.get("created_by", "") or "")[:80],
                ),
            )
            row_id = int(cursor.lastrowid or 0)
            conn.execute("UPDATE campaign_cron SET last_status = ? WHERE name = ?", (str(status or "")[:32], str(job.get("name", "") or "")))
            conn.execute(
                "DELETE FROM campaign_cron_runs WHERE id IN"
                " (SELECT id FROM campaign_cron_runs ORDER BY id DESC LIMIT -1 OFFSET ?)",
                (MAX_RUN_ROWS,),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return row_id


def recent_runs(name: str = "", limit: int = 50) -> list[dict[str, Any]]:
    """Return recent job runs newest-first, optionally for one job."""
    conn = _conn()
    sql = "SELECT * FROM campaign_cron_runs"
    params: list[Any] = []
    if name:
        sql += " WHERE name = ?"
        params.append(str(name))
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(500, int(limit or 50))))
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "id": int(row["id"]),
            "job_id": int(row["job_id"]),
            "name": str(row["name"]),
            "ts": float(row["ts"]),
            "status": str(row["status"]),
            "detail": str(row["detail"]),
            "duration_ms": float(row["duration_ms"]),
            "created_by": str(row["created_by"]),
        }
        for row in rows
    ]


def _claim_due(now: float, limit: int = 20) -> list[dict[str, Any]]:
    """Atomically claim due jobs, advancing ``next_run`` before execution."""
    conn = _conn()
    claimed: list[dict[str, Any]] = []
    with _WRITE_LOCK:
        _begin(conn)
        try:
            _legacy_import(conn)
            rows = conn.execute(
                "SELECT * FROM campaign_cron WHERE enabled = 1 AND next_run > 0 AND next_run <= ?"
                " ORDER BY next_run ASC LIMIT ?",
                (now, max(1, min(100, int(limit or 20)))),
            ).fetchall()
            for raw in rows:
                job = _decode_row(raw)
                old_next = float(job["next_run"] or 0.0)
                try:
                    following = next_run_for(job["schedule"], old_next)
                    period = max(1.0, following - old_next)
                    new_next = next_run_for(job["schedule"], now)
                except Exception as exc:
                    log.warning("cron job %s has an invalid schedule: %s", job["name"], exc)
                    conn.execute(
                        "UPDATE campaign_cron SET enabled = 0, next_run = 0, last_status = ?, updated_at = ?"
                        " WHERE name = ?",
                        ("invalid_schedule", now, job["name"]),
                    )
                    continue
                missed = job["misfire"] == "skip" and (now - old_next) > max(period * MISFIRE_SKIP_PERIODS, 60.0)
                cursor = conn.execute(
                    "UPDATE campaign_cron SET next_run = ?, last_run = ?, last_status = ?, updated_at = ?"
                    " WHERE name = ? AND enabled = 1 AND next_run = ?",
                    (new_next, now, "missed" if missed else "claimed", now, job["name"], old_next),
                )
                if int(cursor.rowcount or 0) != 1:
                    continue
                job["next_run"] = new_next
                job["last_run"] = now
                job["last_status"] = "missed" if missed else "claimed"
                if missed:
                    conn.execute(
                        "INSERT INTO campaign_cron_runs (job_id, name, ts, status, detail, duration_ms, created_by)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (
                            int(job.get("id", 0) or 0),
                            job["name"],
                            now,
                            "missed",
                            f"missed schedule at {old_next:.0f}",
                            0.0,
                            job.get("created_by", "")[:80],
                        ),
                    )
                    continue
                claimed.append(job)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return claimed


def _shared_shell() -> Any:
    """Lazily build the process-wide LazyOwn shell for command/chain jobs."""
    global _SHELL
    with _SHELL_LOCK:
        if _SHELL is None:
            from lazyown import LazyOwnShell

            shell = LazyOwnShell()
            try:
                shell.load_yaml_plugins()
            except Exception:
                pass
            _SHELL = shell
        return _SHELL


def _default_command_executor(command: str) -> str:
    """Run one LazyOwn shell command through the shared executor surface."""
    try:
        from modules.loop.executor_surface import ExecutorSurface
        from utils import resolve_alias

        shell = _shared_shell()
        surface = ExecutorSurface(
            shell,
            stream=lambda _line: None,
            cancelled={"flag": False},
            verb_timeout=DEFAULT_TIMEOUT_SEC,
            auto_pwn_timeout=max(DEFAULT_TIMEOUT_SEC, 600.0),
            resolve_alias=lambda line: resolve_alias(shell, line),
        )
        return str(surface.dispatch(command) or "")
    except Exception as exc:
        return f"execution failed: {exc}"


def _default_task_creator(goal: str, description: str) -> dict[str, Any]:
    """Create a loop task through the canonical engine entry point."""
    from modules.lazy_loop import LazyLoopEngine

    return LazyLoopEngine().create_task(goal, description)


def _command_status(output: str) -> str:
    """Classify a command job output as ok or failed."""
    text = str(output or "").lstrip().lower()
    if text.startswith("execution failed") or text.startswith("authorization") or text.startswith("error:"):
        return "failed"
    return "ok"


def _run_chain_job(
    payload: dict[str, Any],
    *,
    shell: Any = None,
    executor: Callable[[str], str] | None = None,
) -> tuple[str, str]:
    """Execute one chain cron job and return (status, detail)."""
    from modules.chain_registry import get as get_chain
    from modules.chain_runner import ChainRunner

    chain_name = str(payload.get("chain", "") or "").strip()
    chain = get_chain(chain_name)
    if chain is None:
        return "failed", f"chain unavailable: {chain_name}"
    tokens = {str(k): str(v) for k, v in dict(payload.get("vars") or {}).items()}
    target = str(payload.get("target", "") or "").strip()
    if target:
        tokens.setdefault("target", target)
    tokens.setdefault("adaptive", "1")
    active_shell = shell
    if active_shell is None and executor is None:
        try:
            active_shell = _shared_shell()
        except Exception:
            active_shell = None
    replanner = None
    try:
        from cli.apt_chain_support import build_adaptive_replanner

        replanner = build_adaptive_replanner()
    except Exception:
        replanner = None
    try:
        runner = ChainRunner(
            chain,
            tokens=tokens,
            shell=active_shell,
            executor=executor,
            replanner=replanner,
            total_timeout=float(DEFAULT_TIMEOUT_SEC),
        )
        result = runner.run()
    except Exception as exc:
        return "failed", f"chain run failed: {exc}"
    detail = f"chain {chain_name} ok={bool(result.ok)} run={result.run_id} {result.reason or ''}".strip()
    return ("ok" if result.ok else "failed"), detail


def _execute_job(
    job: dict[str, Any],
    *,
    executor: Callable[[str], str] | None = None,
    shell: Any = None,
    task_creator: Callable[[str, str], dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Dispatch one claimed job by kind; never raises."""
    kind = str(job.get("kind", "") or "command")
    payload = dict(job.get("payload") or {})
    try:
        if kind == "command":
            command = str(payload.get("command", "") or "").strip()
            if not command:
                return "failed", "empty command"
            run = executor if executor is not None else _default_command_executor
            output = str(run(command) or "")
            return _command_status(output), output[-800:]
        if kind == "chain":
            return _run_chain_job(payload, shell=shell, executor=executor)
        if kind == "task":
            creator = task_creator if task_creator is not None else _default_task_creator
            goal = str(payload.get("goal", "") or "").strip()
            description = str(payload.get("description", "") or "").strip()
            if not goal:
                return "failed", "empty goal"
            created = creator(goal, description)
            task_id = str((created or {}).get("task_id", "") or "")
            return ("ok" if task_id else "failed"), f"task {task_id}".strip()
        return "failed", f"unknown job kind: {kind}"
    except Exception as exc:
        return "failed", f"job error: {exc}"


def run_job(
    name: str,
    *,
    executor: Callable[[str], str] | None = None,
    shell: Any = None,
    task_creator: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one job now on operator demand and record the run."""
    job = get_job(name)
    if job is None:
        return {"ok": False, "error": f"unknown job: {name}"}
    started = time.monotonic()
    status, detail = _execute_job(job, executor=executor, shell=shell, task_creator=task_creator)
    duration_ms = (time.monotonic() - started) * 1000.0
    record_run(job, status, detail, duration_ms)
    return {
        "ok": status == "ok",
        "name": job["name"],
        "kind": job["kind"],
        "status": status,
        "detail": detail[:800],
        "duration_ms": round(duration_ms, 2),
    }


def run_due(
    now: float | None = None,
    *,
    executor: Callable[[str], str] | None = None,
    shell: Any = None,
    task_creator: Callable[[str, str], dict[str, Any]] | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Claim and execute every due job, returning one result per run.

    Concurrent tickers are safe: each job is claimed with a
    compare-and-swap on ``next_run`` before execution.
    """
    stamp = float(now if now is not None else time.time())
    claimed = _claim_due(stamp, limit=limit)
    results: list[dict[str, Any]] = []
    for job in claimed:
        started = time.monotonic()
        status, detail = _execute_job(job, executor=executor, shell=shell, task_creator=task_creator)
        duration_ms = (time.monotonic() - started) * 1000.0
        record_run(job, status, detail, duration_ms, now=stamp)
        results.append(
            {
                "name": job["name"],
                "kind": job["kind"],
                "status": status,
                "detail": detail[:800],
                "duration_ms": round(duration_ms, 2),
            }
        )
    return results


class _CronTicker:
    """Background ticker: apscheduler when installed, stdlib thread otherwise."""

    def __init__(self, tick_sec: float = 1.0, executor=None, shell=None) -> None:
        """Bind tick interval and optional execution overrides."""
        self.tick_sec = max(0.2, float(tick_sec or 1.0))
        self.executor = executor
        self.shell = shell
        self.backend = ""
        self._scheduler: Any = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _tick(self) -> None:
        """Run due jobs once; never raise into the ticker."""
        try:
            run_due(executor=self.executor, shell=self.shell)
        except Exception as exc:
            log.warning("campaign cron tick failed: %s", exc)

    def _loop(self) -> None:
        """Stdlib fallback loop firing :meth:`_tick` until stopped."""
        while not self._stop.wait(self.tick_sec):
            self._tick()

    def start(self) -> None:
        """Start the ticker (idempotent at the module level)."""
        try:
            from apscheduler.schedulers.background import BackgroundScheduler

            scheduler = BackgroundScheduler(daemon=True)
            scheduler.add_job(
                self._tick,
                "interval",
                seconds=self.tick_sec,
                id="campaign_cron",
                max_instances=1,
                coalesce=True,
            )
            scheduler.start()
            self._scheduler = scheduler
            self.backend = "apscheduler"
            return
        except Exception:
            self.backend = "thread"
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="campaign-cron")
        self._thread.start()

    @property
    def running(self) -> bool:
        """Return whether the ticker backend is alive."""
        if self.backend == "apscheduler" and self._scheduler is not None:
            try:
                return bool(self._scheduler.running)
            except Exception:
                return False
        return bool(self._thread is not None and self._thread.is_alive())

    def stop(self) -> None:
        """Stop the ticker backend."""
        if self.backend == "apscheduler" and self._scheduler is not None:
            try:
                self._scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._scheduler = None
        self._stop.set()


def start_scheduler(tick_sec: float = 1.0, executor=None, shell=None) -> dict[str, Any]:
    """Start the persistent campaign cron ticker (idempotent).

    Args:
        tick_sec: Tick interval seconds.
        executor: Optional command executor override (tests).
        shell: Optional shell override for chain jobs.

    Returns:
        Scheduler status mapping.
    """
    global _SCHEDULER
    with _SCHEDULER_LOCK:
        if _SCHEDULER is None or not _SCHEDULER.running:
            _SCHEDULER = _CronTicker(tick_sec=tick_sec, executor=executor, shell=shell)
            _SCHEDULER.start()
    return scheduler_status()


def stop_scheduler() -> None:
    """Stop the campaign cron ticker if running."""
    global _SCHEDULER
    with _SCHEDULER_LOCK:
        if _SCHEDULER is not None:
            _SCHEDULER.stop()
            _SCHEDULER = None


def scheduler_status() -> dict[str, Any]:
    """Return ticker status plus job counters."""
    jobs = list_jobs()
    enabled = [job for job in jobs if job.get("enabled")]
    upcoming = [float(job["next_run"]) for job in enabled if float(job.get("next_run", 0.0) or 0.0) > 0]
    ticker = _SCHEDULER
    return {
        "running": bool(ticker is not None and ticker.running),
        "backend": str(ticker.backend if ticker is not None else ""),
        "tick_sec": float(ticker.tick_sec if ticker is not None else 1.0),
        "jobs": len(jobs),
        "enabled": len(enabled),
        "next_run": min(upcoming) if upcoming else 0.0,
    }


__all__ = [
    "LEGACY_MCP_CRON_FILE",
    "VALID_KINDS",
    "VALID_MISFIRE",
    "add_job",
    "get_job",
    "list_jobs",
    "next_run_for",
    "parse_schedule",
    "recent_runs",
    "record_run",
    "remove_job",
    "run_due",
    "run_job",
    "scheduler_status",
    "set_enabled",
    "start_scheduler",
    "stop_scheduler",
]
