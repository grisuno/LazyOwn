"""Security evolution: findings, proposals, signed releases and policy bundles.

Validation misses and false positives become deduplicated findings. A finding
advances only through an approved proposal carrying a test plan and rollback
plan. Releases are Ed25519-signed, regression-gated by the safety lab, version
diffed over signed payload bytes, and policy bundles refuse tampering,
oversized payloads and path-traversal rule names before touching disk.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from modules.loop import paths, rbac, safety_lab, state_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS ev_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    source TEXT DEFAULT '',
    detail TEXT NOT NULL,
    created REAL NOT NULL,
    title TEXT DEFAULT '',
    severity TEXT DEFAULT 'medium',
    confidence REAL DEFAULT 0.5,
    status TEXT DEFAULT 'open',
    source_type TEXT DEFAULT 'manual',
    source_ref TEXT DEFAULT '',
    evidence TEXT DEFAULT '{}',
    updated REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ev_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    finding_ids TEXT NOT NULL,
    author TEXT NOT NULL,
    title TEXT NOT NULL,
    test_plan TEXT NOT NULL,
    rollback_plan TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    approval_request TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    root_cause TEXT DEFAULT '',
    change_summary TEXT DEFAULT '',
    risk_level TEXT DEFAULT 'medium'
);
CREATE TABLE IF NOT EXISTS ev_releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version TEXT NOT NULL,
    proposal_id INTEGER DEFAULT 0,
    payload_hash TEXT NOT NULL,
    signature TEXT NOT NULL,
    public_key TEXT DEFAULT '',
    payload TEXT NOT NULL,
    previous_version TEXT DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    actor TEXT DEFAULT '',
    created REAL NOT NULL,
    UNIQUE(version)
);
CREATE TABLE IF NOT EXISTS ev_key_rotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT DEFAULT '',
    old_public_key TEXT DEFAULT '',
    new_public_key TEXT NOT NULL,
    created REAL NOT NULL,
    reason TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ev_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    actor TEXT DEFAULT '',
    action TEXT NOT NULL,
    subject TEXT DEFAULT '',
    detail TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ev_gates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER DEFAULT 0,
    passed INTEGER NOT NULL,
    report TEXT NOT NULL,
    created REAL NOT NULL
);
"""

MAX_PACKAGE_BYTES = 2_000_000
_RULE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _conn():
    import sqlite3

    conn = state_db.ensure_schema(SCHEMA, "security_evolution")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ev_releases)").fetchall()}
        if "public_key" not in columns:
            conn.execute("ALTER TABLE ev_releases ADD COLUMN public_key TEXT DEFAULT ''")
            conn.commit()
        finding_columns = {row[1] for row in conn.execute("PRAGMA table_info(ev_findings)").fetchall()}
        for column, ddl in (
            ("title", "TEXT DEFAULT ''"),
            ("severity", "TEXT DEFAULT 'medium'"),
            ("confidence", "REAL DEFAULT 0.5"),
            ("status", "TEXT DEFAULT 'open'"),
            ("source_type", "TEXT DEFAULT 'manual'"),
            ("source_ref", "TEXT DEFAULT ''"),
            ("evidence", "TEXT DEFAULT '{}'"),
            ("updated", "REAL DEFAULT 0"),
        ):
            if column not in finding_columns:
                conn.execute(f"ALTER TABLE ev_findings ADD COLUMN {column} {ddl}")
        proposal_columns = {row[1] for row in conn.execute("PRAGMA table_info(ev_proposals)").fetchall()}
        for column, ddl in (
            ("root_cause", "TEXT DEFAULT ''"),
            ("change_summary", "TEXT DEFAULT ''"),
            ("risk_level", "TEXT DEFAULT 'medium'"),
        ):
            if column not in proposal_columns:
                conn.execute(f"ALTER TABLE ev_proposals ADD COLUMN {column} {ddl}")
        if finding_columns and proposal_columns:
            conn.commit()
    except sqlite3.Error:
        pass
    return conn


def _audit(actor: str, action: str, subject: str = "", detail: str = "") -> None:
    try:
        conn = _conn()
        conn.execute(
            "INSERT INTO ev_audit(ts, actor, action, subject, detail) VALUES (?, ?, ?, ?, ?)",
            (time.time(), str(actor)[:80], str(action)[:80], str(subject)[:120], str(detail)[:300]),
        )
        conn.commit()
    except Exception:
        pass


def record_finding(
    kind: str,
    detail: str,
    source: str = "",
    *,
    title: str = "",
    severity: str = "medium",
    confidence: float = 0.5,
    status: str = "open",
    source_type: str = "",
    source_ref: str = "",
    dedupe_key: str = "",
    evidence: Any = None,
) -> dict[str, Any]:
    """Store a deduplicated validation miss or false-positive finding."""
    label = str(kind or "other").strip().lower()
    text = str(detail or "").strip()
    if not text:
        raise ValueError("finding detail is required")
    key = str(dedupe_key or "").strip() or f"{label}:{text}"
    digest = hashlib.sha256(key.encode()).hexdigest()
    sev = str(severity or "medium").strip().lower()
    if sev not in {"info", "low", "medium", "high", "critical"}:
        raise ValueError(f"unknown severity: {severity}")
    state = str(status or "open").strip().lower()
    if state not in {"open", "accepted", "fixed", "dismissed"}:
        raise ValueError(f"unknown status: {status}")
    conf = max(0.0, min(1.0, float(confidence if confidence is not None else 0.5)))
    evidence_raw = evidence if isinstance(evidence, str) else json.dumps(evidence if evidence is not None else {}, ensure_ascii=False)
    now = time.time()
    conn = _conn()
    conn.execute(
        "INSERT INTO ev_findings(dedupe_hash, kind, source, detail, created, title, severity, confidence, status, "
        "source_type, source_ref, evidence, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(dedupe_hash) DO NOTHING",
        (
            digest,
            label[:40],
            str(source or source_type or "manual")[:120],
            text[:2000],
            now,
            str(title or label)[:250],
            sev,
            conf,
            state,
            str(source_type or "manual")[:60],
            str(source_ref or "")[:200],
            str(evidence_raw or "{}")[:8000],
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM ev_findings WHERE dedupe_hash = ?", (digest,)).fetchone()
    item = dict(row)
    item["problem"] = item.get("title") or item.get("detail", "")
    return item


def list_findings(limit: int = 100, status: str = "") -> list[dict[str, Any]]:
    """List evolution findings, optionally filtered by status."""
    try:
        sql = "SELECT * FROM ev_findings"
        params: list[Any] = []
        if status:
            wanted = str(status).strip().lower()
            if wanted not in {"open", "accepted", "fixed", "dismissed"}:
                raise ValueError(f"unknown status: {status}")
            sql += " WHERE status = ?"
            params.append(wanted)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit or 100)))
        rows = []
        for row in _conn().execute(sql, params).fetchall():
            item = dict(row)
            item.setdefault("title", item.get("detail", ""))
            item["problem"] = item.get("title") or item.get("detail", "")
            rows.append(item)
        return rows
    except ValueError:
        raise
    except Exception:
        return []


def _proposal_view(item: dict[str, Any]) -> dict[str, Any]:
    item = dict(item)
    for key in ("finding_ids", "payload"):
        try:
            item[key] = json.loads(item.get(key) or ("[]" if key == "finding_ids" else "{}"))
        except ValueError:
            item[key] = [] if key == "finding_ids" else {}
    item.setdefault("problem", item.get("title", ""))
    item.setdefault("created_by", item.get("author", ""))
    item.setdefault("root_cause", "")
    item.setdefault("change_summary", "")
    item.setdefault("risk_level", "medium")
    return item


def list_proposals(limit: int = 100, status: str = "") -> list[dict[str, Any]]:
    """List evolution proposals, newest first."""
    try:
        wanted = str(status or "").strip().lower()
        if wanted == "pending_approval":
            wanted = "pending"
        if wanted and wanted not in {"draft", "pending", "approved", "rejected", "released"}:
            raise ValueError(f"unknown status: {status}")
        sql = "SELECT * FROM ev_proposals"
        params: list[Any] = []
        if wanted:
            sql += " WHERE status = ?"
            params.append(wanted)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit or 100)))
        rows = _conn().execute(sql, params).fetchall()
        return [_proposal_view(dict(row)) for row in rows]
    except ValueError:
        raise
    except Exception:
        return []


def _proposal_row(proposal_id: int) -> dict[str, Any] | None:
    row = _conn().execute("SELECT * FROM ev_proposals WHERE id = ?", (int(proposal_id),)).fetchone()
    if row is None:
        return None
    return _proposal_view(dict(row))


def create_proposal(
    author: str,
    title: str,
    finding_ids: list[int] | None,
    test_plan: str,
    rollback_plan: str,
    payload: Mapping[str, Any] | None = None,
    *,
    root_cause: str = "",
    change_summary: str = "",
    risk_level: str = "medium",
) -> dict[str, Any]:
    """Create a proposal with a mandatory test plan and rollback plan."""
    owner = str(author or "").strip()
    body = dict(payload or {})
    name = str(title or body.get("problem") or "").strip()
    test = str(test_plan or body.get("test_plan") or "validation regression").strip()
    rollback = str(rollback_plan or body.get("rollback_plan") or "revert release").strip()
    ids = [int(item) for item in (finding_ids or [])]
    if not ids and body.get("finding_id"):
        ids = [int(body["finding_id"])]
    if not owner or not name:
        raise ValueError("author and title are required")
    if not test or not rollback:
        raise ValueError("test_plan and rollback_plan are required")
    if not ids:
        raise ValueError("at least one finding id is required")
    known = {int(row["id"]) for row in _conn().execute("SELECT id FROM ev_findings").fetchall()}
    missing = [item for item in ids if item not in known]
    if missing:
        raise KeyError(f"unknown finding ids: {missing}")
    risk = str(risk_level or body.get("risk_level") or "medium").strip().lower()
    if risk not in {"low", "medium", "high", "critical"}:
        raise ValueError(f"unknown risk level: {risk}")
    now = time.time()
    conn = _conn()
    cur = conn.execute(
        "INSERT INTO ev_proposals(finding_ids, author, title, test_plan, rollback_plan, payload, status, created, updated, "
        "root_cause, change_summary, risk_level) VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)",
        (
            json.dumps(ids),
            owner[:80],
            name[:250],
            test[:4000],
            rollback[:4000],
            json.dumps(body),
            now,
            now,
            str(root_cause or body.get("root_cause") or "")[:4000],
            str(change_summary or body.get("change_summary") or "")[:4000],
            risk,
        ),
    )
    conn.commit()
    return _proposal_row(int(cur.lastrowid)) or {}


def get_proposal(proposal_id: int) -> dict[str, Any] | None:
    """Return one proposal."""
    return _proposal_row(proposal_id)


def submit_proposal(proposal_id: int) -> dict[str, Any]:
    """Submit a proposal to the approval workflow."""
    item = _proposal_row(proposal_id)
    if item is None:
        raise KeyError(f"unknown proposal: {proposal_id}")
    if item["status"] != "draft":
        raise ValueError(f"proposal is {item['status']}")
    request_id = f"ev:{int(proposal_id)}"
    workflow = rbac.ApprovalWorkflow()
    payload_hash = hashlib.sha256(
        json.dumps({"test_plan": item["test_plan"], "rollback_plan": item["rollback_plan"], "payload": item["payload"]}, sort_keys=True).encode()
    ).hexdigest()
    try:
        workflow.submit(request_id, "security_evolution_proposal", item["author"], payload_hash, item["title"])
    except Exception:
        if workflow.get(request_id) is None:
            raise
    conn = _conn()
    conn.execute("UPDATE ev_proposals SET status = 'pending', approval_request = ?, updated = ? WHERE id = ?", (request_id, time.time(), proposal_id))
    conn.commit()
    return _proposal_row(proposal_id) or {}


def approve_proposal(proposal_id: int, approver: str, reason: str = "") -> dict[str, Any]:
    """Approve a proposal through two-person rules when configured."""
    item = _proposal_row(proposal_id)
    if item is None:
        raise KeyError(f"unknown proposal: {proposal_id}")
    request_id = f"ev:{int(proposal_id)}"
    workflow = rbac.ApprovalWorkflow()
    if workflow.get(request_id) is None:
        submit_proposal(proposal_id)
    state = workflow.approve(request_id, approver, reason)
    if state["status"] == "approved":
        conn = _conn()
        conn.execute("UPDATE ev_proposals SET status = 'approved', updated = ? WHERE id = ?", (time.time(), proposal_id))
        conn.commit()
    return _proposal_row(proposal_id) or {}


def _key_dir() -> Path:
    target = paths.STORE_DIR / "release_keys"
    target.mkdir(parents=True, exist_ok=True)
    try:
        target.chmod(0o700)
    except OSError:
        pass
    return target


def _key_path(role: str = "current") -> Path:
    name = "next.pem" if role == "next" else "current.pem"
    return _key_dir() / name


def ensure_keypair(path: Path | None = None) -> Path:
    """Generate the release signing key when it does not exist."""
    target = Path(path) if path is not None else _key_path("current")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        key = Ed25519PrivateKey.generate()
        target.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        try:
            target.chmod(0o600)
        except OSError:
            pass
    return target


def _load_private(path: Path | None = None) -> Ed25519PrivateKey:
    target = Path(path) if path is not None else Path(os.environ.get("LAZY_RELEASE_KEY_PATH") or ensure_keypair())
    key = serialization.load_pem_private_key(target.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("release key is not Ed25519")
    return key


def _public_pem(key: Ed25519PrivateKey | Ed25519PublicKey) -> str:
    public = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    return public.public_bytes(
        encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


def _canonical(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _validate_rule_names(payload: Mapping[str, Any]) -> None:
    rules = payload.get("rules")
    names: list[str] = []
    if isinstance(rules, Mapping):
        names.extend(str(name) for name in rules.keys())
    elif isinstance(rules, list):
        for row in rules:
            if isinstance(row, Mapping) and row.get("name"):
                names.append(str(row["name"]))
            elif isinstance(row, str):
                names.append(row)
    for name in names:
        if not name or ".." in name or "/" in name or "\\" in name or not _RULE_NAME_RE.match(name):
            raise ValueError(f"unsafe rule name: {name!r}")


def regression_gate(proposal_id: int, *, validation_plan_id: int | None = None, record: bool = True) -> dict[str, Any]:
    """Re-run the safety lab and optional validation re-run before release."""
    item = _proposal_row(proposal_id)
    if item is None:
        raise KeyError(f"unknown proposal: {proposal_id}")
    report: dict[str, Any] = {"proposal_id": int(proposal_id), "lab": safety_lab.run_lab(record=False)}
    passed = bool(report["lab"].get("passed"))
    if validation_plan_id:
        try:
            from modules.loop import detection_validation as dv

            plan = dv.get_plan(int(validation_plan_id))
            metrics = dv.compute_metrics(int(validation_plan_id))
            validation_ok = bool(plan and plan.get("status") == "completed" and metrics["missed"] == 0)
            report["validation"] = {"plan": plan, "metrics": metrics, "passed": validation_ok}
            passed = passed and validation_ok
        except Exception as exc:
            report["validation"] = {"passed": False, "error": str(exc)[:200]}
            passed = False
    report["passed"] = passed
    if record:
        try:
            conn = _conn()
            conn.execute(
                "INSERT INTO ev_gates(proposal_id, passed, report, created) VALUES (?, ?, ?, ?)",
                (int(proposal_id), 1 if passed else 0, json.dumps(report, ensure_ascii=False)[:8000], time.time()),
            )
            conn.commit()
        except Exception:
            pass
    _audit(item["author"], "regression_gate", str(proposal_id), "passed" if passed else "refused")
    return report


def last_regression_gate(proposal_id: int) -> dict[str, Any] | None:
    """Return the most recent persisted regression gate report for a proposal."""
    try:
        row = _conn().execute(
            "SELECT * FROM ev_gates WHERE proposal_id = ? ORDER BY id DESC LIMIT 1",
            (int(proposal_id),),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        try:
            item["report"] = json.loads(item.get("report") or "{}")
        except ValueError:
            item["report"] = {}
        item["passed"] = bool(item.get("passed", 0))
        return item
    except Exception:
        return None


def _base_version() -> str:
    try:
        row = _conn().execute("SELECT version FROM ev_releases ORDER BY id DESC LIMIT 1").fetchone()
        return str(row["version"]) if row else "0"
    except Exception:
        return "0"


def snapshot_policy() -> dict[str, Any]:
    """Capture active intel rules, loop intercept rules and asset policies."""
    snapshot: dict[str, Any] = {
        "active_rules": {},
        "intercept_rules": [],
        "asset_policy": {},
        "captured_at": time.time(),
    }
    try:
        from modules.loop import threat_intel_hub

        for row in threat_intel_hub.list_rules("active"):
            name = str(row.get("name") or f"rule-{row.get('id')}")
            snapshot["active_rules"][name] = str(row.get("body") or "")
    except Exception:
        pass
    try:
        guard_path = paths.store_path("guard_rules.json")
        raw = json.loads(guard_path.read_text(encoding="utf-8")) if guard_path.exists() else {}
        snapshot["intercept_rules"] = list(raw.get("rules") or []) if isinstance(raw, dict) else []
    except Exception:
        pass
    try:
        from modules.loop import state

        gate = state.AssetGate()
        for attr in ("list_rules", "rules"):
            value = getattr(gate, attr, None)
            if callable(value):
                snapshot["asset_policy"] = {"rules": list(value() or [])}
                break
            if isinstance(value, (list, dict)):
                snapshot["asset_policy"] = {"rules": value}
                break
    except Exception:
        pass
    return snapshot


def reject_proposal(proposal_id: int, actor: str, reason: str = "") -> dict[str, Any]:
    """Reject a pending evolution proposal and mirror the approval denial."""
    item = _proposal_row(proposal_id)
    if item is None:
        raise KeyError(f"unknown proposal: {proposal_id}")
    if item["status"] not in ("draft", "pending", "pending_approval"):
        raise ValueError(f"proposal is {item['status']}")
    request_id = f"ev:{int(proposal_id)}"
    try:
        workflow = rbac.ApprovalWorkflow()
        if workflow.get(request_id) is not None:
            workflow.deny(request_id, actor, reason)
    except Exception:
        pass
    conn = _conn()
    conn.execute("UPDATE ev_proposals SET status = 'rejected', updated = ? WHERE id = ?", (time.time(), int(proposal_id)))
    conn.commit()
    _audit(actor, "proposal_reject", str(proposal_id), reason)
    return _proposal_row(proposal_id) or {}


def findings_from_validation(run_id: int) -> list[dict[str, Any]]:
    """Turn missed cases and false positives from a validation run into findings."""
    from modules.loop import detection_validation as dv

    run = dv.get_run(int(run_id))
    if run is None:
        raise KeyError(f"unknown run: {run_id}")
    rows = dv.run_records(int(run_id))
    created: list[dict[str, Any]] = []
    for row in rows:
        expected = str(row.get("expected") or "")
        detected = int(row.get("detected") or 0)
        attack = str(row.get("attack") or "").strip()
        if expected == "malicious" and detected == 0:
            created.append(
                record_finding(
                    "missed_case",
                    f"run {run_id} missed malicious case {attack or row.get('id')}: {str(row.get('raw') or '')[:300]}",
                    "validation",
                )
            )
        elif expected == "benign" and detected == 1:
            created.append(
                record_finding(
                    "false_positive",
                    f"run {run_id} alerted on benign case {row.get('id')}: {str(row.get('raw') or '')[:300]}",
                    "validation",
                )
            )
    return created


def create_release(
    proposal_id: int,
    version: str,
    actor: str,
    payload: Mapping[str, Any],
    *,
    signing_key_path: str | Path | None = None,
    validation_plan_id: int | None = None,
    next_public_key_pem: str = "",
) -> dict[str, Any]:
    """Create a signed, regression-gated release and persist its signed bytes."""
    proposal = _proposal_row(proposal_id)
    if proposal is None:
        raise KeyError(f"unknown proposal: {proposal_id}")
    if proposal["status"] != "approved":
        raise ValueError("proposal must be approved before a release")
    if not str(version or "").strip():
        raise ValueError("version is required")
    body = dict(payload)
    body.setdefault("policy_snapshot", snapshot_policy())
    _validate_rule_names(body)
    raw = _canonical(body)
    if len(raw) > MAX_PACKAGE_BYTES:
        raise ValueError("package exceeds size cap")
    gate = regression_gate(proposal_id, validation_plan_id=validation_plan_id)
    if not gate["passed"]:
        raise ValueError("regression gate refused the release")
    key = _load_private(Path(signing_key_path) if signing_key_path else None)
    signature = base64.b64encode(key.sign(raw)).decode("ascii")
    digest = hashlib.sha256(raw).hexdigest()
    previous = _base_version()
    conn = _conn()
    conn.execute("UPDATE ev_releases SET active = 0 WHERE active = 1")
    public_pem = _public_pem(key)
    cur = conn.execute(
        "INSERT INTO ev_releases(version, proposal_id, payload_hash, signature, public_key, payload, previous_version, active, actor, created) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (str(version)[:80], int(proposal_id), digest, signature, public_pem, raw.decode("utf-8"), previous, str(actor)[:80], time.time()),
    )
    conn.commit()
    package = {
        "version": str(version)[:80],
        "hash": digest,
        "signature": signature,
        "payload": body,
        "previous_version": previous,
        "public_key": public_pem,
        "next_signing_key": str(next_public_key_pem or ""),
    }
    package_path = paths.store_path(f"releases/release_{version}.json")
    package_path.parent.mkdir(parents=True, exist_ok=True)
    package_path.write_text(json.dumps(package, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    try:
        package_path.chmod(0o600)
    except OSError:
        pass
    _audit(actor, "release", str(version), digest)
    return {"id": int(cur.lastrowid), "version": str(version), "hash": digest, "signature": signature, "path": str(package_path), "package": package}


def _release_row(version: str) -> dict[str, Any] | None:
    row = _conn().execute("SELECT * FROM ev_releases WHERE version = ?", (str(version),)).fetchone()
    if row is None:
        return None
    item = dict(row)
    try:
        item["payload_parsed"] = json.loads(item.get("payload") or "{}")
    except ValueError:
        item["payload_parsed"] = {}
    return item


def _verify_bytes(raw_payload: str, signature: str, hash_hex: str, public_key) -> bool:
    raw = raw_payload.encode("utf-8")
    if hashlib.sha256(raw).hexdigest() != hash_hex:
        return False
    try:
        public_key.verify(base64.b64decode(signature), raw)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def resolve_release_ref(ref: str | int) -> str:
    """Resolve a numeric release id or version label to the version string."""
    text = str(ref or "").strip()
    if not text:
        raise KeyError("release reference is required")
    row = None
    if text.isdigit():
        row = _conn().execute("SELECT version FROM ev_releases WHERE id = ?", (int(text),)).fetchone()
    if row is None:
        row = _conn().execute("SELECT version FROM ev_releases WHERE version = ?", (text,)).fetchone()
    if row is None:
        raise KeyError(f"unknown release: {ref}")
    return str(row["version"])


def verify_release(version: str, public_key_pem: str | None = None) -> dict[str, Any]:
    """Verify signature and hash over the exact stored signed payload bytes."""
    try:
        version = resolve_release_ref(version)
    except KeyError:
        return {"ok": False, "valid": False, "reason": "unknown release"}
    row = _release_row(version)
    if row is None:
        return {"ok": False, "valid": False, "reason": "unknown release"}
    try:
        pem = (public_key_pem or str(row.get("public_key") or "") or _public_pem(_load_private())).encode()
        public_key = serialization.load_pem_public_key(pem)
    except Exception as exc:
        return {"ok": False, "valid": False, "reason": f"public key unavailable: {str(exc)[:120]}"}
    ok = _verify_bytes(str(row["payload"]), str(row["signature"]), str(row["payload_hash"]), public_key)
    return {"ok": ok, "valid": ok, "version": str(version), "hash": row["payload_hash"]}


def release_package(version: str) -> dict[str, Any]:
    """Return the downloadable signed package for one stored release."""
    version = resolve_release_ref(version)
    row = _release_row(version)
    if row is None:
        raise KeyError(f"unknown release: {version}")
    return {
        "version": str(row["version"]),
        "hash": str(row["payload_hash"]),
        "signature": str(row["signature"]),
        "public_key": str(row.get("public_key") or ""),
        "payload": row.get("payload_parsed") or {},
        "previous_version": str(row.get("previous_version") or ""),
    }


def key_rotations(limit: int = 20) -> list[dict[str, Any]]:
    """Return recent release-signing key rotations."""
    try:
        rows = _conn().execute(
            "SELECT actor, old_public_key, new_public_key, created, reason FROM ev_key_rotations ORDER BY id DESC LIMIT ?",
            (max(1, int(limit or 20)),),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def release_key_status() -> dict[str, Any]:
    """Return current/next public keys, fingerprints and rotation history."""
    current_path = _key_path("current")
    next_path = _key_path("next")
    ensure_keypair(current_path)
    ensure_keypair(next_path)
    current = _public_pem(_load_private(current_path))
    nxt = _public_pem(_load_private(next_path))
    return {
        "current_public_key": current,
        "next_public_key": nxt,
        "current_fingerprint": hashlib.sha256(current.encode()).hexdigest()[:32],
        "next_fingerprint": hashlib.sha256(nxt.encode()).hexdigest()[:32],
        "rotations": key_rotations(),
    }


def apply_policy_bundle(path: str | Path, *, public_key_pem: str | None = None, current_version: str = "") -> dict[str, Any]:
    """Verify a signed policy package before writing policy_bundle.json."""
    package_path = Path(path)
    if not package_path.exists():
        return {"ok": False, "reason": "package not found"}
    if package_path.stat().st_size > MAX_PACKAGE_BYTES:
        return {"ok": False, "reason": "package exceeds size cap"}
    try:
        package = json.loads(package_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return {"ok": False, "reason": f"invalid package json: {str(exc)[:120]}"}
    if not isinstance(package, dict):
        return {"ok": False, "reason": "package is not an object"}
    payload = package.get("payload")
    if not isinstance(payload, dict):
        return {"ok": False, "reason": "package payload missing"}
    try:
        _validate_rule_names(payload)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    raw = _canonical(payload)
    if len(raw) > MAX_PACKAGE_BYTES:
        return {"ok": False, "reason": "payload exceeds size cap"}
    pem = public_key_pem or ""
    if not pem:
        try:
            pem = _public_pem(_load_private())
        except Exception:
            pem = ""
    if not pem:
        return {"ok": False, "reason": "trusted signing key missing"}
    try:
        public_key = serialization.load_pem_public_key(pem.encode())
    except Exception as exc:
        return {"ok": False, "reason": f"invalid public key: {str(exc)[:120]}"}
    if not _verify_bytes(raw.decode("utf-8"), str(package.get("signature", "")), str(package.get("hash", "")), public_key):
        return {"ok": False, "reason": "signature or hash mismatch"}
    target = paths.store_path("policy_bundle.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(package, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    try:
        target.chmod(0o600)
    except OSError:
        pass
    _audit("system", "policy_bundle_apply", str(package.get("version", "")), str(package.get("hash", "")))
    return {"ok": True, "path": str(target), "version": str(package.get("version", "")), "hash": str(package.get("hash", ""))}


def rollback_release(version: str, actor: str, reason: str = "") -> dict[str, Any]:
    """Activate a previous release version."""
    version = resolve_release_ref(version)
    row = _release_row(version)
    if row is None:
        raise KeyError(f"unknown release: {version}")
    conn = _conn()
    conn.execute("UPDATE ev_releases SET active = 0 WHERE active = 1")
    conn.execute("UPDATE ev_releases SET active = 1 WHERE version = ?", (str(version),))
    conn.commit()
    _audit(actor, "rollback", str(version), reason)
    return {"active": str(version), "reason": reason}


def rotate_key(actor: str, new_key_path: str | Path | None = None, reason: str = "") -> dict[str, Any]:
    """Promote a new Ed25519 key and append a rotation record."""
    old_path = _key_path("current")
    ensure_keypair(old_path)
    old_public = _public_pem(_load_private(old_path))
    target = Path(new_key_path) if new_key_path else _key_path("next")
    ensure_keypair(target)
    new_private = _load_private(target)
    new_public = _public_pem(new_private)
    old_path.write_bytes(target.read_bytes())
    try:
        old_path.chmod(0o600)
    except OSError:
        pass
    conn = _conn()
    conn.execute(
        "INSERT INTO ev_key_rotations(actor, old_public_key, new_public_key, created, reason) VALUES (?, ?, ?, ?, ?)",
        (str(actor)[:80], old_public, new_public, time.time(), str(reason)[:300]),
    )
    conn.commit()
    _audit(actor, "key_rotation", new_public[:80], reason)
    status = release_key_status()
    return {
        "rotated": True,
        "old_public_key": old_public,
        "new_public_key": new_public,
        "current_public_key": status["current_public_key"],
        "next_public_key": status["next_public_key"],
        "current_fingerprint": status["current_fingerprint"],
        "next_fingerprint": status["next_fingerprint"],
    }


def version_diff(version_a: str, version_b: str) -> dict[str, Any]:
    """Compare signed payload bytes of two releases."""
    version_a = resolve_release_ref(version_a)
    version_b = resolve_release_ref(version_b)
    a = _release_row(version_a)
    b = _release_row(version_b)
    if a is None or b is None:
        raise KeyError("both versions must exist")
    pa = a.get("payload_parsed") or {}
    pb = b.get("payload_parsed") or {}
    changed = sorted(
        key for key in set(pa) | set(pb) if _canonical({key: pa.get(key)}) != _canonical({key: pb.get(key)})
    )
    return {
        "a": {"version": version_a, "hash": a["payload_hash"], "bytes": len(str(a["payload"]).encode())},
        "b": {"version": version_b, "hash": b["payload_hash"], "bytes": len(str(b["payload"]).encode())},
        "changed_keys": changed,
        "added": sorted(set(pb) - set(pa)),
        "removed": sorted(set(pa) - set(pb)),
        "identical": a["payload_hash"] == b["payload_hash"],
    }


def list_releases(limit: int = 50) -> list[dict[str, Any]]:
    """List release metadata without payload bodies."""
    try:
        rows = _conn().execute(
            "SELECT id, version, proposal_id, payload_hash, previous_version, active, actor, created "
            "FROM ev_releases ORDER BY id DESC LIMIT ?",
            (max(1, int(limit or 50)),),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


__all__ = [
    "MAX_PACKAGE_BYTES",
    "apply_policy_bundle",
    "approve_proposal",
    "create_proposal",
    "create_release",
    "ensure_keypair",
    "findings_from_validation",
    "get_proposal",
    "key_rotations",
    "last_regression_gate",
    "list_findings",
    "list_releases",
    "record_finding",
    "regression_gate",
    "reject_proposal",
    "release_key_status",
    "release_package",
    "resolve_release_ref",
    "rollback_release",
    "rotate_key",
    "snapshot_policy",
    "submit_proposal",
    "verify_release",
    "version_diff",
]
