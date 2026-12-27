"""Detection validation plans, connector import and metrics.

An authorized plan records owner, window, asset scope, detector and stop
conditions. Only an approved, complete plan can run. Observed results arrive
through CSV, JSONL or Syslog parsers that never drop an unreadable line: each
bad record returns with its line number and reason. Metrics always carry
their denominators.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
from typing import Any

from modules.loop import rbac, state_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS dv_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    detector TEXT DEFAULT '',
    window_start REAL NOT NULL,
    window_end REAL NOT NULL,
    scope TEXT NOT NULL,
    stop_conditions TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    approval_request TEXT DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dv_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL,
    started REAL NOT NULL,
    finished REAL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    stop_reason TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS dv_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    technique TEXT DEFAULT '',
    expected_alert INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL,
    UNIQUE(plan_id, name)
);
CREATE TABLE IF NOT EXISTS dv_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL,
    run_id INTEGER DEFAULT 0,
    ts REAL NOT NULL,
    expected TEXT DEFAULT '',
    detected INTEGER NOT NULL DEFAULT 0,
    attack TEXT DEFAULT '',
    latency_ms REAL DEFAULT 0,
    evidence_complete INTEGER NOT NULL DEFAULT 1,
    source TEXT DEFAULT '',
    raw TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS dv_import_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL,
    line_no INTEGER NOT NULL,
    reason TEXT NOT NULL,
    raw TEXT DEFAULT '',
    created REAL NOT NULL
);
"""

FORMATS = frozenset({"csv", "jsonl", "syslog"})
_SYSLOG_RE = re.compile(r"^(?:<(\d{1,3})>)?(?:(\d+)\s+)?(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+(\S+)\s+(\S+)\s+(.*)$")


def _conn():
    return state_db.ensure_schema(SCHEMA, "detection_validation")


def _approval_request_id(plan_id: int) -> str:
    return f"dv:{int(plan_id)}"


def _plan_hash(plan: dict[str, Any]) -> str:
    body = json.dumps(
        {
            "owner": plan.get("owner"),
            "name": plan.get("name"),
            "detector": plan.get("detector"),
            "window_start": plan.get("window_start"),
            "window_end": plan.get("window_end"),
            "scope": plan.get("scope"),
            "stop_conditions": plan.get("stop_conditions"),
        },
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def create_plan(
    owner: str,
    name: str,
    window_start: float,
    window_end: float,
    scope: list[str] | str,
    stop_conditions: list[str] | str,
    detector: str = "",
    *,
    cases: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a complete validation plan in ``draft`` status."""
    author = str(owner or "").strip()
    title = str(name or "").strip()
    if isinstance(scope, str):
        scope = [item.strip() for item in scope.replace("\n", ",").split(",") if item.strip()]
    scope_rows = [str(item).strip() for item in (scope or []) if str(item).strip()]
    stops = stop_conditions if isinstance(stop_conditions, list) else [str(stop_conditions or "").strip()]
    stops = [str(item).strip() for item in stops if str(item).strip()]
    if not author or not title:
        raise ValueError("owner and name are required")
    if float(window_end) <= float(window_start):
        raise ValueError("window_end must be after window_start")
    if not scope_rows:
        raise ValueError("scope is required")
    if not stops:
        raise ValueError("stop conditions are required")
    now = time.time()
    conn = _conn()
    cur = conn.execute(
        "INSERT INTO dv_plans(owner, name, detector, window_start, window_end, scope, stop_conditions, status, created, updated) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)",
        (author[:80], title[:200], str(detector or "")[:120], float(window_start), float(window_end), json.dumps(scope_rows), json.dumps(stops), now, now),
    )
    conn.commit()
    plan_id = int(cur.lastrowid)
    for case in cases or []:
        if isinstance(case, dict):
            name_case = str(case.get("name") or "").strip()
            if name_case:
                add_case(
                    plan_id,
                    name_case,
                    str(case.get("technique") or ""),
                    bool(case.get("expected_alert", True)),
                )
    return get_plan(plan_id) or {}


def add_case(plan_id: int, name: str, technique: str = "", expected_alert: bool = True) -> dict[str, Any]:
    """Add one validation case to a plan."""
    plan = get_plan(plan_id)
    if plan is None:
        raise KeyError(f"unknown plan: {plan_id}")
    label = str(name or "").strip()
    if not label:
        raise ValueError("case name is required")
    conn = _conn()
    try:
        cur = conn.execute(
            "INSERT INTO dv_cases(plan_id, name, technique, expected_alert, created) VALUES (?, ?, ?, ?, ?)",
            (int(plan_id), label[:200], str(technique or "")[:120], 1 if expected_alert else 0, time.time()),
        )
        conn.commit()
    except Exception as exc:
        if "UNIQUE" in str(exc).upper():
            raise ValueError(f"case already exists: {label}") from exc
        raise
    row = conn.execute("SELECT * FROM dv_cases WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    return dict(row)


def list_cases(plan_id: int) -> list[dict[str, Any]]:
    """Return all cases belonging to one validation plan."""
    try:
        rows = _conn().execute("SELECT * FROM dv_cases WHERE plan_id = ? ORDER BY id", (int(plan_id),)).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def get_case_by_name(plan_id: int, name: str) -> dict[str, Any] | None:
    """Return one plan case by its unique name."""
    for row in list_cases(plan_id):
        if str(row.get("name", "")).lower() == str(name or "").strip().lower():
            return row
    return None


def get_plan(plan_id: int) -> dict[str, Any] | None:
    """Return one plan with parsed lists."""
    row = _conn().execute("SELECT * FROM dv_plans WHERE id = ?", (int(plan_id),)).fetchone()
    if row is None:
        return None
    item = dict(row)
    for key in ("scope", "stop_conditions"):
        try:
            item[key] = json.loads(item.get(key) or "[]")
        except ValueError:
            item[key] = []
    try:
        item["cases"] = list_cases(int(plan_id))
    except Exception:
        item["cases"] = []
    return item


def list_plans(status: str = "") -> list[dict[str, Any]]:
    """List plans, optionally filtered by status."""
    sql = "SELECT id FROM dv_plans"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY id DESC"
    return [item for row in _conn().execute(sql, params).fetchall() if (item := get_plan(int(row["id"])))]


def submit_plan(plan_id: int) -> dict[str, Any]:
    """Submit a draft plan to the two-person approval workflow."""
    plan = get_plan(plan_id)
    if plan is None:
        raise KeyError(f"unknown plan: {plan_id}")
    if plan["status"] != "draft":
        raise ValueError(f"plan is {plan['status']}")
    request_id = _approval_request_id(plan_id)
    workflow = rbac.ApprovalWorkflow()
    try:
        workflow.submit(request_id, "detection_validation_plan", plan["owner"], _plan_hash(plan), plan["name"])
    except Exception:
        existing = workflow.get(request_id)
        if existing is None:
            raise
    conn = _conn()
    conn.execute("UPDATE dv_plans SET status = 'pending', approval_request = ?, updated = ? WHERE id = ?", (request_id, time.time(), plan_id))
    conn.commit()
    return get_plan(plan_id) or {}


def approve_plan(plan_id: int, approver: str, reason: str = "") -> dict[str, Any]:
    """Approve a plan; two-person mode requires two distinct approvers."""
    plan = get_plan(plan_id)
    if plan is None:
        raise KeyError(f"unknown plan: {plan_id}")
    request_id = _approval_request_id(plan_id)
    workflow = rbac.ApprovalWorkflow()
    if workflow.get(request_id) is None:
        submit_plan(plan_id)
    state = workflow.approve(request_id, approver, reason)
    if state["status"] == "approved":
        conn = _conn()
        conn.execute("UPDATE dv_plans SET status = 'approved', updated = ? WHERE id = ?", (time.time(), plan_id))
        conn.commit()
    return get_plan(plan_id) or {}


def start_run(plan_id: int, actor: str = "operator") -> dict[str, Any]:
    """Start a run only for an approved, complete, in-window plan."""
    plan = get_plan(plan_id)
    if plan is None:
        raise KeyError(f"unknown plan: {plan_id}")
    if plan["status"] != "approved":
        raise ValueError("only an approved plan can run")
    if not plan["scope"] or not plan["stop_conditions"]:
        raise ValueError("plan is incomplete")
    now = time.time()
    if now < float(plan["window_start"]) or now > float(plan["window_end"]):
        raise ValueError("plan window is not active")
    conn = _conn()
    cur = conn.execute(
        "INSERT INTO dv_runs(plan_id, started, status) VALUES (?, ?, 'running')", (plan_id, now)
    )
    conn.execute("UPDATE dv_plans SET status = 'running', updated = ? WHERE id = ?", (now, plan_id))
    conn.commit()
    return get_run(int(cur.lastrowid)) or {}


def stop_run(run_id: int, reason: str = "operator") -> dict[str, Any]:
    """Stop a running validation and persist its stop reason."""
    conn = _conn()
    row = conn.execute("SELECT * FROM dv_runs WHERE id = ?", (int(run_id),)).fetchone()
    if row is None:
        raise KeyError(f"unknown run: {run_id}")
    if row["status"] != "running":
        return get_run(int(run_id)) or {}
    now = time.time()
    conn.execute("UPDATE dv_runs SET status = 'stopped', finished = ?, stop_reason = ? WHERE id = ?", (now, str(reason)[:300], int(run_id)))
    conn.execute("UPDATE dv_plans SET status = 'completed', updated = ? WHERE id = ?", (now, int(row["plan_id"])))
    conn.commit()
    return get_run(int(run_id)) or {}


def get_run(run_id: int) -> dict[str, Any] | None:
    """Return one validation run."""
    row = _conn().execute("SELECT * FROM dv_runs WHERE id = ?", (int(run_id),)).fetchone()
    return dict(row) if row else None


def _record_error(plan_id: int, line_no: int, reason: str, raw: str) -> None:
    conn = _conn()
    conn.execute(
        "INSERT INTO dv_import_errors(plan_id, line_no, reason, raw, created) VALUES (?, ?, ?, ?, ?)",
        (int(plan_id), int(line_no), str(reason)[:300], str(raw)[:800], time.time()),
    )
    conn.commit()


def _normalise_record(row: dict[str, Any], cases_by_name: dict[str, bool] | None = None) -> dict[str, Any]:
    expected = str(row.get("expected") or row.get("label") or "").strip().lower()
    case_name = str(row.get("case") or row.get("case_name") or row.get("technique") or "").strip()
    if expected in ("malicious", "attack", "true", "1", "yes", "positive"):
        expected = "malicious"
    elif expected in ("benign", "normal", "false", "0", "no", "negative"):
        expected = "benign"
    elif cases_by_name and case_name:
        expected = "malicious" if cases_by_name.get(case_name.lower(), True) else "benign"
    elif "observed" in row:
        expected = "malicious"
    else:
        raise ValueError("expected label must be malicious or benign")
    detected_raw = row.get("detected", row.get("alert", row.get("hit", row.get("observed", False))))
    detected = str(detected_raw).strip().lower() in ("1", "true", "yes", "y", "alert", "detected", "observed")
    latency = float(row.get("latency_ms", row.get("latency", 0.0)) or 0.0)
    evidence = str(row.get("evidence", row.get("evidence_complete", "1"))).strip().lower() not in ("0", "false", "no", "")
    return {
        "expected": expected,
        "detected": 1 if detected else 0,
        "attack": str(row.get("attack") or row.get("technique") or case_name or "")[:120],
        "latency_ms": max(0.0, latency),
        "evidence_complete": 1 if evidence else 0,
        "source": str(row.get("source") or row.get("alert_ref") or row.get("severity") or "")[:80],
        "raw": json.dumps(row, ensure_ascii=False)[:800],
    }


def _parse_csv(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], [{"line_no": 1, "reason": "csv header missing", "raw": ""}]
    for line_no, raw in enumerate(reader, start=2):
        try:
            rows.append(_normalise_record({str(k).strip().lower(): v for k, v in raw.items() if k is not None}))
        except Exception as exc:
            errors.append({"line_no": line_no, "reason": str(exc)[:200], "raw": str(raw)[:500]})
    return rows, errors


def _parse_jsonl(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for line_no, raw in enumerate(str(text or "").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("jsonl row is not an object")
            rows.append(_normalise_record(data))
        except Exception as exc:
            errors.append({"line_no": line_no, "reason": str(exc)[:200], "raw": raw[:500]})
    return rows, errors


def _syslog_parts(line: str) -> tuple[str, str] | None:
    """Return ``(source, body)`` for RFC5424 or RFC3164 lines."""
    value = re.sub(r"^<\d{1,3}>", "", str(line or "").strip())
    if not value:
        return None
    if re.match(r"^\d+\s+\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+", value):
        parts = value.split(" ", 6)
        if len(parts) == 7:
            return parts[2], parts[6].strip()
    match = re.match(r"^(?:\S{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+)?(\S+)\s+([^:]+):\s*(.*)$", value)
    if match:
        return match.group(1), match.group(3).strip()
    return None


def _parse_syslog(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for line_no, raw in enumerate(str(text or "").splitlines(), start=1):
        if not raw.strip():
            continue
        parsed_line = _syslog_parts(raw)
        if parsed_line is None:
            errors.append({"line_no": line_no, "reason": "not an RFC5424/RFC3164 syslog line", "raw": raw[:500]})
            continue
        source, body = parsed_line
        payload: dict[str, Any] = {"source": source, "raw": raw[:500]}
        if body.startswith("{"):
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    payload.update(parsed)
                else:
                    raise ValueError("syslog json body is not an object")
            except Exception as exc:
                errors.append({"line_no": line_no, "reason": str(exc)[:200], "raw": raw[:500]})
                continue
        else:
            for token in body.split():
                if "=" in token:
                    key, value = token.split("=", 1)
                    payload[key] = value
        try:
            rows.append(_normalise_record(payload))
        except Exception as exc:
            errors.append({"line_no": line_no, "reason": str(exc)[:200], "raw": raw[:500]})
    return rows, errors


def import_results(plan_id: int, content: str, fmt: str = "jsonl", run_id: int = 0) -> dict[str, Any]:
    """Parse connector output and store valid records plus line-specific errors."""
    choice = str(fmt or "jsonl").strip().lower()
    if choice not in FORMATS:
        raise ValueError(f"unknown connector format: {fmt}")
    text = str(content or "")
    if choice == "csv":
        rows, errors = _parse_csv(text)
    elif choice == "jsonl":
        rows, errors = _parse_jsonl(text)
    else:
        rows, errors = _parse_syslog(text)
    conn = _conn()
    now = time.time()
    for row in rows:
        conn.execute(
            "INSERT INTO dv_records(plan_id, run_id, ts, expected, detected, attack, latency_ms, evidence_complete, source, raw) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (int(plan_id), int(run_id or 0), now, row["expected"], row["detected"], row["attack"], row["latency_ms"], row["evidence_complete"], row["source"], row["raw"]),
        )
    conn.commit()
    for error in errors:
        _record_error(plan_id, int(error["line_no"]), str(error["reason"]), str(error["raw"]))
    return {
        "plan_id": int(plan_id),
        "format": choice,
        "imported": len(rows),
        "errors": errors,
        "error_count": len(errors),
    }


def _rows(plan_id: int, run_id: int = 0) -> list[dict[str, Any]]:
    sql = "SELECT * FROM dv_records WHERE plan_id = ?"
    params: list[Any] = [int(plan_id)]
    if run_id:
        sql += " AND run_id = ?"
        params.append(int(run_id))
    sql += " ORDER BY id"
    return [dict(row) for row in _conn().execute(sql, params).fetchall()]


def import_run_results(run_id: int, results: list[dict[str, Any]], notes: str = "") -> dict[str, Any]:
    """Import structured run results (case/observed) and close the run."""
    run = get_run(int(run_id))
    if run is None:
        raise KeyError(f"unknown run: {run_id}")
    if run.get("status") != "running":
        raise ValueError(f"run is {run.get('status')}")
    rows_in = [dict(item) for item in (results or []) if isinstance(item, dict)]
    if not rows_in:
        raise ValueError("no results supplied")
    cases = {str(c.get("name", "")).lower(): bool(c.get("expected_alert", 1)) for c in list_cases(int(run["plan_id"]))}
    normalized: list[dict[str, Any]] = []
    rejected: list[str] = []
    for item in rows_in:
        try:
            payload = {
                "case": str(item.get("case") or item.get("case_name") or item.get("name") or ""),
                "observed": item.get("observed", item.get("detected", item.get("alert", False))),
                "expected_alert": cases.get(str(item.get("case") or item.get("case_name") or item.get("name") or "").lower(), True),
                "attack": str(item.get("case") or item.get("case_name") or item.get("technique") or ""),
                "latency_ms": item.get("latency_ms", 0.0),
                "alert_ref": item.get("alert_ref", ""),
                "severity": item.get("severity", ""),
                "evidence": item.get("evidence", item.get("evidence_complete", "1")),
                "source": item.get("source", item.get("alert_ref", "")),
            }
            normalized.append(_normalise_record(payload, cases))
        except Exception as exc:
            rejected.append(str(exc)[:200])
    if not normalized:
        raise ValueError("no readable results: " + "; ".join(rejected)[:300])
    conn = _conn()
    now = time.time()
    for row in normalized:
        conn.execute(
            "INSERT INTO dv_records(plan_id, run_id, ts, expected, detected, attack, latency_ms, evidence_complete, source, raw) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(run["plan_id"]),
                int(run_id),
                now,
                row["expected"],
                row["detected"],
                row["attack"],
                row["latency_ms"],
                row["evidence_complete"],
                row["source"],
                row["raw"],
            ),
        )
    conn.execute(
        "UPDATE dv_runs SET status = 'completed', finished = ?, stop_reason = ? WHERE id = ?",
        (now, str(notes or "completed")[:300], int(run_id)),
    )
    conn.execute("UPDATE dv_plans SET status = 'completed', updated = ? WHERE id = ?", (now, int(run["plan_id"])))
    conn.commit()
    result = get_run(int(run_id)) or {}
    result["accepted"] = len(normalized)
    result["rejected"] = rejected
    return result


def import_run_export(run_id: int, content: str, fmt: str = "jsonl", notes: str = "") -> dict[str, Any]:
    """Import a connector export (csv/jsonl/syslog) into one run."""
    run = get_run(int(run_id))
    if run is None:
        raise KeyError(f"unknown run: {run_id}")
    choice = str(fmt or "jsonl").strip().lower()
    if choice not in FORMATS:
        raise ValueError(f"unknown connector format: {fmt}")
    cases = {str(c.get("name", "")).lower(): bool(c.get("expected_alert", 1)) for c in list_cases(int(run["plan_id"]))}
    text = str(content or "")
    errors: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    if choice == "csv":
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValueError("csv header missing")
        for line_no, raw in enumerate(reader, start=2):
            try:
                rows.append(_normalise_record({str(k).strip().lower(): v for k, v in raw.items() if k is not None}, cases))
            except Exception as exc:
                errors.append({"line_no": line_no, "reason": str(exc)[:200], "raw": str(raw)[:500]})
    elif choice == "jsonl":
        for line_no, raw in enumerate(text.splitlines(), start=1):
            if not raw.strip():
                continue
            try:
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("jsonl row is not an object")
                rows.append(_normalise_record(data, cases))
            except Exception as exc:
                errors.append({"line_no": line_no, "reason": str(exc)[:200], "raw": raw[:500]})
    else:
        for line_no, raw in enumerate(text.splitlines(), start=1):
            if not raw.strip():
                continue
            parsed_line = _syslog_parts(raw)
            if parsed_line is None:
                errors.append({"line_no": line_no, "reason": "not an RFC5424/RFC3164 syslog line", "raw": raw[:500]})
                continue
            source, body = parsed_line
            payload: dict[str, Any] = {"source": source, "raw": raw[:500]}
            try:
                if body.startswith("{"):
                    parsed = json.loads(body)
                    if not isinstance(parsed, dict):
                        raise ValueError("syslog json body is not an object")
                    payload.update(parsed)
                else:
                    for token in body.split():
                        if "=" in token:
                            key, value = token.split("=", 1)
                            payload[key] = value
                rows.append(_normalise_record(payload, cases))
            except Exception as exc:
                errors.append({"line_no": line_no, "reason": str(exc)[:200], "raw": raw[:500]})
    if not rows:
        raise ValueError("no readable records")
    conn = _conn()
    now = time.time()
    for row in rows:
        conn.execute(
            "INSERT INTO dv_records(plan_id, run_id, ts, expected, detected, attack, latency_ms, evidence_complete, source, raw) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(run["plan_id"]),
                int(run_id),
                now,
                row["expected"],
                row["detected"],
                row["attack"],
                row["latency_ms"],
                row["evidence_complete"],
                row["source"],
                row["raw"],
            ),
        )
    conn.execute(
        "UPDATE dv_runs SET status = 'completed', finished = ?, stop_reason = ? WHERE id = ?",
        (now, str(notes or "imported")[:300], int(run_id)),
    )
    conn.execute("UPDATE dv_plans SET status = 'completed', updated = ? WHERE id = ?", (now, int(run["plan_id"])))
    conn.commit()
    for error in errors:
        _record_error(int(run["plan_id"]), int(error["line_no"]), str(error["reason"]), str(error["raw"]))
    result = get_run(int(run_id)) or {}
    result["accepted"] = len(rows)
    result["rejected"] = errors
    return result


def cancel_run(run_id: int, reason: str) -> dict[str, Any]:
    """Cancel a running validation run; a reason is mandatory."""
    text = str(reason or "").strip()
    if not text:
        raise ValueError("a cancellation reason is required")
    run = get_run(int(run_id))
    if run is None:
        raise KeyError(f"unknown run: {run_id}")
    if run.get("status") != "running":
        raise ValueError(f"run is {run.get('status')}")
    return stop_run(int(run_id), text)


def report_for_run(run_id: int) -> dict[str, Any]:
    """Return plan, run, run-scoped metrics and records."""
    run = get_run(int(run_id))
    if run is None:
        raise KeyError(f"unknown run: {run_id}")
    plan_id = int(run["plan_id"])
    plan = get_plan(plan_id)
    if plan is None:
        raise KeyError(f"unknown plan: {plan_id}")
    metrics = compute_metrics(plan_id, run_id=int(run_id))
    return {
        "plan": plan,
        "run": run,
        "metrics": metrics,
        "runs": list_runs(plan_id),
        "records": [dict(row) for row in _conn().execute("SELECT * FROM dv_records WHERE run_id = ? ORDER BY id", (int(run_id),)).fetchall()],
        "errors": import_errors(plan_id, limit=200),
    }


def compute_metrics(plan_id: int, run_id: int = 0) -> dict[str, Any]:
    """Compute detection metrics with explicit denominators and latency."""
    rows = _rows(plan_id, run_id=run_id)
    malicious = [row for row in rows if row.get("expected") == "malicious"]
    benign = [row for row in rows if row.get("expected") == "benign"]
    tp = sum(1 for row in malicious if int(row.get("detected", 0)) == 1)
    fn = len(malicious) - tp
    fp = sum(1 for row in benign if int(row.get("detected", 0)) == 1)
    tn = len(benign) - fp
    latencies = [float(row.get("latency_ms", 0.0) or 0.0) for row in rows if int(row.get("detected", 0)) == 1]
    evidence_complete = sum(1 for row in rows if int(row.get("evidence_complete", 0)) == 1)
    return {
        "plan_id": int(plan_id),
        "total": len(rows),
        "malicious": {"expected": len(malicious), "detected": tp, "missed": fn},
        "benign": {"expected": len(benign), "alerts": fp, "quiet": tn},
        "detection_rate": round(tp / len(malicious), 4) if malicious else 0.0,
        "detection_rate_denominator": len(malicious),
        "false_positive_rate": round(fp / len(benign), 4) if benign else 0.0,
        "false_positive_rate_denominator": len(benign),
        "missed": fn,
        "false_positives": fp,
        "avg_alert_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
        "latency_denominator": len(latencies),
        "evidence_completeness": round(evidence_complete / len(rows), 4) if rows else 0.0,
        "evidence_completeness_denominator": len(rows),
        "missed_cases": [
            {"id": row.get("id"), "attack": row.get("attack"), "source": row.get("source"), "raw": row.get("raw")}
            for row in malicious
            if int(row.get("detected", 0)) == 0
        ][:100],
        "false_positive_cases": [
            {"id": row.get("id"), "source": row.get("source"), "raw": row.get("raw")}
            for row in benign
            if int(row.get("detected", 0)) == 1
        ][:100],
    }


def run_records(run_id: int, limit: int = 5000) -> list[dict[str, Any]]:
    """Return validation records imported for one run."""
    try:
        rows = _conn().execute(
            "SELECT * FROM dv_records WHERE run_id = ? ORDER BY id LIMIT ?",
            (int(run_id), max(1, min(20000, int(limit or 5000)))),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def list_runs(plan_id: int = 0, limit: int = 50) -> list[dict[str, Any]]:
    """List validation runs, optionally filtered to one plan."""
    try:
        sql = "SELECT * FROM dv_runs"
        params: list[Any] = []
        if plan_id:
            sql += " WHERE plan_id = ?"
            params.append(int(plan_id))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(500, int(limit or 50))))
        return [dict(row) for row in _conn().execute(sql, params).fetchall()]
    except Exception:
        return []


def report(plan_id: int) -> dict[str, Any]:
    """Return one validation report: plan, metrics, runs, records and errors."""
    plan = get_plan(plan_id)
    if plan is None:
        raise KeyError(f"unknown plan: {plan_id}")
    return {
        "plan": plan,
        "metrics": compute_metrics(plan_id),
        "runs": list_runs(plan_id),
        "records": records(plan_id, limit=500),
        "errors": import_errors(plan_id, limit=200),
    }


def import_errors(plan_id: int, limit: int = 100) -> list[dict[str, Any]]:
    """Return unreadable connector rows with line numbers."""
    try:
        rows = _conn().execute(
            "SELECT line_no, reason, raw, created FROM dv_import_errors WHERE plan_id = ? ORDER BY id DESC LIMIT ?",
            (int(plan_id), max(1, int(limit or 100))),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def records(plan_id: int, limit: int = 500) -> list[dict[str, Any]]:
    """Return imported validation records."""
    try:
        rows = _conn().execute(
            "SELECT * FROM dv_records WHERE plan_id = ? ORDER BY id DESC LIMIT ?",
            (int(plan_id), max(1, int(limit or 500))),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


__all__ = [
    "FORMATS",
    "add_case",
    "approve_plan",
    "cancel_run",
    "compute_metrics",
    "create_plan",
    "get_plan",
    "get_run",
    "get_case_by_name",
    "import_errors",
    "import_results",
    "import_run_export",
    "import_run_results",
    "list_cases",
    "list_plans",
    "list_runs",
    "records",
    "report",
    "report_for_run",
    "run_records",
    "start_run",
    "stop_run",
    "submit_plan",
]
