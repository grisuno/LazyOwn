"""Role-based access and two-person approval for loop operations.

Roles are data, permissions are checked by the API surface before mutating,
and any workflow that changes security policy requires an approval record.
Once two approver-capable accounts exist, approval requires two distinct
approvers and the author cannot approve their own request.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any

from modules.loop import state_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS rbac_accounts (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL,
    password_hash TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rbac_requests (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    author TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    mode TEXT NOT NULL DEFAULT 'single',
    required INTEGER NOT NULL DEFAULT 1,
    approvers TEXT NOT NULL DEFAULT '[]',
    reason TEXT DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rbac_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    subject TEXT DEFAULT '',
    detail TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rbac_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_BOOTSTRAP_KEY = "admin_bootstrapped"

ROLES: tuple[str, ...] = (
    "admin",
    "security_admin",
    "security_operator",
    "approver",
    "operator",
    "auditor",
    "viewer",
)
APPROVER_ROLES = frozenset({"admin", "security_admin", "approver"})
PERMISSIONS: dict[str, frozenset[str]] = {
    "admin": frozenset(
        {
            "read",
            "run_task",
            "approve",
            "manage_accounts",
            "manage_policy",
            "manage_intel",
            "emergency_stop",
            "revoke_sessions",
            "audit_export",
            "edit_prompt",
            "manage_releases",
            "manage_database",
        }
    ),
    "security_admin": frozenset(
        {
            "read",
            "approve",
            "manage_policy",
            "manage_intel",
            "emergency_stop",
            "revoke_sessions",
            "audit_export",
            "manage_releases",
            "manage_database",
        }
    ),
    "security_operator": frozenset({"read", "run_task", "manage_intel", "audit_export"}),
    "approver": frozenset({"read", "approve", "audit_export"}),
    "operator": frozenset({"read", "run_task", "edit_prompt"}),
    "auditor": frozenset({"read", "audit_export"}),
    "viewer": frozenset({"read"}),
}
ACTION_PERMISSION = {
    "approve": "approve",
    "emergency_stop": "emergency_stop",
    "revoke_sessions": "revoke_sessions",
    "release": "manage_releases",
    "promote": "manage_policy",
    "rollback": "manage_releases",
    "export": "audit_export",
}


PASSWORD_MIN_LEN = 8
PASSWORD_MAX_LEN = 72
PASSWORD_ITERATIONS = 200_000


def _conn():
    import sqlite3

    conn = state_db.ensure_schema(SCHEMA, "rbac")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(rbac_accounts)").fetchall()}
        if "password_hash" not in columns:
            conn.execute("ALTER TABLE rbac_accounts ADD COLUMN password_hash TEXT DEFAULT ''")
            conn.commit()
    except sqlite3.Error:
        pass
    return conn


def _hash_password(password: str) -> str:
    raw = str(password or "")
    if len(raw.encode("utf-8")) < PASSWORD_MIN_LEN or len(raw.encode("utf-8")) > PASSWORD_MAX_LEN:
        raise ValueError(f"password must be {PASSWORD_MIN_LEN}-{PASSWORD_MAX_LEN} bytes")
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    parts = str(stored or "").split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected = bytes.fromhex(parts[3])
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", str(password or "").encode("utf-8"), salt, iterations)
    return hmac.compare_digest(digest, expected)


def _audit(actor: str, action: str, subject: str = "", detail: str = "") -> None:
    try:
        conn = _conn()
        conn.execute(
            "INSERT INTO rbac_audit(ts, actor, action, subject, detail) VALUES (?, ?, ?, ?, ?)",
            (time.time(), str(actor)[:80], str(action)[:80], str(subject)[:120], str(detail)[:300]),
        )
        conn.commit()
    except Exception:
        pass


def record_audit(actor: str, action: str, subject: str = "", detail: str = "") -> None:
    """Append one audit row to the shared RBAC audit trail.

    Args:
        actor: Principal performing the action.
        action: Short action identifier.
        subject: Affected resource identifier.
        detail: Bounded non-secret detail text.
    """
    _audit(actor, action, subject, detail)


def register_account(
    name: str,
    role: str,
    *,
    active: bool = True,
    password: str | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Create or update a named account with one of the seven roles.

    Args:
        name: Account name.
        role: Role name from :data:`ROLES`.
        active: Whether the account is enabled.
        password: Optional initial password, hashed at rest.
        commit: Commit immediately; False keeps the caller's transaction open.
    """
    key = str(name or "").strip().lower()
    role_name = str(role or "").strip().lower()
    if not key:
        raise ValueError("account name is required")
    if role_name not in ROLES:
        raise ValueError(f"unknown role: {role_name}")
    conn = _conn()
    password_hash = _hash_password(password) if password is not None else None
    conn.execute(
        "INSERT INTO rbac_accounts(name, role, active, created, password_hash) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET role=excluded.role, active=excluded.active, "
        "password_hash=CASE WHEN ? IS NULL THEN rbac_accounts.password_hash ELSE excluded.password_hash END",
        (key, role_name, 1 if active else 0, time.time(), password_hash or "", password_hash),
    )
    if commit:
        conn.commit()
        _audit(key, "account_upsert", role_name)
    row = conn.execute("SELECT rowid AS id, password_hash FROM rbac_accounts WHERE name = ?", (key,)).fetchone()
    return {
        "id": int(row["id"]) if row else 0,
        "name": key,
        "username": key,
        "role": role_name,
        "active": bool(active),
        "enabled": bool(active),
        "password_set": bool(row and str(row["password_hash"] or "")),
    }


def create_user(name: str, password: str, role: str) -> dict[str, Any]:
    """Create one named account with an initial password (unique name)."""
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("account name is required")
    if key in {str(row.get("name", "")).lower() for row in list_users()}:
        raise ValueError(f"account already exists: {key}")
    role_name = str(role or "viewer").strip().lower()
    if role_name not in ROLES:
        raise ValueError(f"unknown role: {role_name}")
    account = register_account(key, role_name, active=True, password=password)
    return account


def resolve_user(ref: str | int) -> dict[str, Any]:
    """Resolve a numeric rowid or lower-case username to one user record."""
    text = str(ref or "").strip()
    for row in list_users():
        if text.isdigit() and int(row.get("id", 0) or 0) == int(text):
            return row
        if str(row.get("name", "")).lower() == text.lower():
            return row
    raise KeyError(f"unknown account: {text}")


def update_user(name: str, *, role: str | None = None, active: bool | None = None) -> dict[str, Any]:
    """Update role or active flag for one existing account."""
    key = str(name or "").strip().lower()
    row = next((item for item in list_users() if str(item.get("name", "")).lower() == key), None)
    if row is None:
        raise KeyError(f"unknown account: {key}")
    new_role = str(role if role is not None else row.get("role", "viewer")).strip().lower()
    new_active = bool(row.get("active", True)) if active is None else bool(active)
    return register_account(key, new_role, active=new_active)


def set_password(name: str, password: str, actor: str = "system") -> dict[str, Any]:
    """Reset one existing account's password hash."""
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("account name is required")
    conn = _conn()
    row = conn.execute("SELECT name FROM rbac_accounts WHERE name = ?", (key,)).fetchone()
    if row is None:
        raise KeyError(f"unknown account: {key}")
    conn.execute("UPDATE rbac_accounts SET password_hash = ? WHERE name = ?", (_hash_password(password), key))
    conn.commit()
    _audit(actor, "password_reset", key)
    return {"name": key, "password_set": True}


def verify_password(name: str, password: str) -> bool:
    """Verify one account password without exposing its hash."""
    try:
        row = _conn().execute(
            "SELECT password_hash FROM rbac_accounts WHERE name = ? AND active = 1",
            (str(name or "").strip().lower(),),
        ).fetchone()
    except Exception:
        return False
    return bool(row and _verify_password(password, str(row["password_hash"] or "")))


def list_users() -> list[dict[str, Any]]:
    """Return account metadata without secret hashes."""
    try:
        rows = _conn().execute(
            "SELECT rowid AS id, name, role, active, created, password_hash FROM rbac_accounts ORDER BY created, name"
        ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "name": str(row["name"]),
                "username": str(row["name"]),
                "role": str(row["role"]),
                "active": bool(row["active"]),
                "enabled": bool(row["active"]),
                "created": float(row["created"] or 0.0),
                "password_set": bool(str(row["password_hash"] or "")),
            }
            for row in rows
        ]
    except Exception:
        return []


def delete_account(name: str, actor: str = "system") -> bool:
    """Remove a named RBAC account; the built-in admin fallback stays usable."""
    key = str(name or "").strip().lower()
    if not key:
        return False
    try:
        conn = _conn()
        cur = conn.execute("DELETE FROM rbac_accounts WHERE name = ?", (key,))
        conn.commit()
        if cur.rowcount:
            _audit(actor, "account_delete", key)
            return True
        return False
    except Exception:
        return False


def list_accounts(active_only: bool = True) -> list[dict[str, Any]]:
    """Return accounts, optionally active only."""
    try:
        conn = _conn()
        sql = "SELECT name, role, active, created FROM rbac_accounts"
        if active_only:
            sql += " WHERE active = 1"
        rows = conn.execute(sql + " ORDER BY created, name").fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def bootstrap_completed() -> bool:
    """Return whether the first-admin bootstrap flag is persisted."""
    try:
        row = _conn().execute(
            "SELECT value FROM rbac_meta WHERE key = ?",
            (_BOOTSTRAP_KEY,),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def bootstrap_admin_once(name: str) -> bool:
    """Create the first admin account at most once under a persisted flag.

    Args:
        name: Verified non-empty operator principal.

    Returns:
        True only when this call actually created the first admin account.
        An existing account set or a previous bootstrap marks the flag and
        returns False; failures leave the flag unset and grant nothing.
    """
    key = str(name or "").strip().lower()
    if not key:
        return False
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        done = conn.execute(
            "SELECT 1 FROM rbac_meta WHERE key = ?",
            (_BOOTSTRAP_KEY,),
        ).fetchone()
        if done is not None:
            conn.rollback()
            return False
        existing = conn.execute("SELECT 1 FROM rbac_accounts LIMIT 1").fetchone()
        if existing is not None:
            conn.execute(
                "INSERT OR REPLACE INTO rbac_meta(key, value) VALUES (?, ?)",
                (_BOOTSTRAP_KEY, str(time.time())),
            )
            conn.commit()
            return False
        register_account(key, "admin", commit=False)
        conn.execute(
            "INSERT OR REPLACE INTO rbac_meta(key, value) VALUES (?, ?)",
            (_BOOTSTRAP_KEY, str(time.time())),
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return False
    _audit(key, "account_bootstrap", "admin")
    return True


def account_role(name: str) -> str:
    """Return the active role name for an account, or an empty string."""
    try:
        row = _conn().execute("SELECT role FROM rbac_accounts WHERE name = ? AND active = 1", (str(name or "").strip().lower(),)).fetchone()
        return str(row["role"]) if row else ""
    except Exception:
        return ""


def role_allows(role: str, permission: str) -> bool:
    """Return whether *role* grants *permission*."""
    allowed = PERMISSIONS.get(str(role or "").strip().lower(), frozenset())
    return str(permission or "").strip() in allowed


def authorize(principal: str, permission: str) -> bool:
    """Return whether an account or role principal may perform a permission."""
    token = str(principal or "").strip().lower()
    account = account_role(token)
    if account:
        return role_allows(account, permission)
    if token in ROLES:
        return role_allows(token, permission)
    return False


def require_permission(principal: str, permission: str) -> None:
    """Raise PermissionError when the principal lacks the permission."""
    if not authorize(principal, permission):
        _audit(principal, "denied", permission)
        raise PermissionError(f"{principal} lacks permission '{permission}'")


def approver_capable(principal: str) -> bool:
    """Return whether the principal can approve a two-person request."""
    return authorize(principal, "approve")


def approver_count() -> int:
    """Return the number of active approver-capable accounts."""
    return sum(1 for row in list_accounts() if str(row.get("role", "")) in APPROVER_ROLES)


class ApprovalWorkflow:
    """Durable approval requests with automatic single/two-person mode."""

    def __init__(self) -> None:
        self._conn = _conn()

    def approval_mode(self) -> str:
        """Return ``two_person`` when at least two approvers exist."""
        return "two_person" if approver_count() >= 2 else "single"

    def submit(self, request_id: str, kind: str, author: str, payload_hash: str, reason: str = "") -> dict[str, Any]:
        """Create a pending approval request."""
        rid = str(request_id or "").strip()
        if not rid:
            raise ValueError("request id is required")
        if not str(payload_hash or "").strip():
            raise ValueError("payload hash is required")
        mode = self.approval_mode()
        required = 2 if mode == "two_person" else 1
        now = time.time()
        self._conn.execute(
            "INSERT INTO rbac_requests(id, kind, author, payload_hash, status, mode, required, approvers, reason, created, updated) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?, '[]', ?, ?, ?)",
            (rid, str(kind)[:80], str(author)[:80], str(payload_hash)[:128], mode, required, str(reason)[:300], now, now),
        )
        self._conn.commit()
        _audit(author, "approval_submit", rid, kind)
        return self.get(rid)

    def get(self, request_id: str) -> dict[str, Any] | None:
        """Return one approval request with parsed approvers."""
        row = self._conn.execute("SELECT * FROM rbac_requests WHERE id = ?", (str(request_id),)).fetchone()
        if row is None:
            return None
        item = dict(row)
        try:
            item["approvers"] = json.loads(item.get("approvers") or "[]")
        except ValueError:
            item["approvers"] = []
        return item

    def approve(self, request_id: str, approver: str, reason: str = "") -> dict[str, Any]:
        """Record one distinct approval; advances to approved when complete."""
        item = self.get(request_id)
        if item is None:
            raise KeyError(f"unknown approval request: {request_id}")
        if item["status"] != "pending":
            raise ValueError(f"request is already {item['status']}")
        approver_key = str(approver or "").strip().lower()
        if not approver_capable(approver_key):
            _audit(approver_key, "approval_denied", request_id, "role cannot approve")
            raise PermissionError("approver lacks approve permission")
        if int(item["required"]) >= 2 and approver_key == str(item["author"]).strip().lower():
            raise PermissionError("author cannot approve their own change")
        approvers = list(item["approvers"])
        if approver_key in [str(name).strip().lower() for name in approvers]:
            raise ValueError("distinct approver required")
        approvers.append(approver_key)
        status = "approved" if len(approvers) >= int(item["required"]) else "pending"
        self._conn.execute(
            "UPDATE rbac_requests SET approvers = ?, status = ?, updated = ? WHERE id = ?",
            (json.dumps(approvers), status, time.time(), request_id),
        )
        self._conn.commit()
        _audit(approver_key, "approval_approve", request_id, reason)
        return self.get(request_id) or item

    def deny(self, request_id: str, actor: str, reason: str = "") -> dict[str, Any]:
        """Deny a pending request for a reason."""
        item = self.get(request_id)
        if item is None:
            raise KeyError(f"unknown approval request: {request_id}")
        if item["status"] != "pending":
            raise ValueError(f"request is already {item['status']}")
        if not authorize(actor, "approve"):
            raise PermissionError("actor lacks approve permission")
        self._conn.execute(
            "UPDATE rbac_requests SET status = 'denied', reason = ?, updated = ? WHERE id = ?",
            (str(reason)[:300], time.time(), request_id),
        )
        self._conn.commit()
        _audit(actor, "approval_deny", request_id, reason)
        return self.get(request_id) or item

    def list(self, status: str = "") -> list[dict[str, Any]]:
        """List requests, optionally filtered by status."""
        sql = "SELECT * FROM rbac_requests"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY created DESC"
        rows = self._conn.execute(sql, params).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["approvers"] = json.loads(item.get("approvers") or "[]")
            except ValueError:
                item["approvers"] = []
            out.append(item)
        return out


def audit_rows(limit: int = 100) -> list[dict[str, Any]]:
    """Return recent RBAC audit rows."""
    try:
        rows = _conn().execute(
            "SELECT ts, actor, action, subject, detail FROM rbac_audit ORDER BY id DESC LIMIT ?",
            (max(1, int(limit or 100)),),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


__all__ = [
    "ACTION_PERMISSION",
    "APPROVER_ROLES",
    "ApprovalWorkflow",
    "PERMISSIONS",
    "ROLES",
    "account_role",
    "approver_capable",
    "bootstrap_admin_once",
    "bootstrap_completed",
    "approver_count",
    "audit_rows",
    "authorize",
    "create_user",
    "delete_account",
    "list_accounts",
    "list_users",
    "record_audit",
    "register_account",
    "resolve_user",
    "set_password",
    "update_user",
    "verify_password",
    "require_permission",
    "role_allows",
]
