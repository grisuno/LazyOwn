"""Unified per-tool-call risk assessment for the autonomous loop.

One decision point combines command-shape signals, active threat indicators
and rules, task taint, scope drift, first-contact policy and host-escape
signals into one explainable verdict. A single weak signal never blocks;
corroboration escalates to ``restrict``, ``pause`` or ``quarantine``. The
module also owns the loop-wide emergency stop, expiring allow exceptions and
session revocation epoch.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Iterable, Mapping
from typing import Any

from modules.loop import state_db

POLICY_VERSION = "2026.1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS runtime_controls (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated REAL NOT NULL,
    actor TEXT DEFAULT '',
    reason TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS risk_exceptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'allow',
    expires_at REAL NOT NULL,
    reason TEXT DEFAULT '',
    actor TEXT DEFAULT '',
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tainted_tasks (
    task_id TEXT PRIMARY KEY,
    reason TEXT DEFAULT '',
    source TEXT DEFAULT '',
    created REAL NOT NULL,
    escalated INTEGER NOT NULL DEFAULT 1,
    expires_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS first_contact (
    task_id TEXT NOT NULL,
    target TEXT NOT NULL,
    first_seen REAL NOT NULL,
    read_only INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (task_id, target)
);
CREATE TABLE IF NOT EXISTS tool_risk_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    task_id TEXT DEFAULT '',
    tool TEXT DEFAULT '',
    command_sha256 TEXT DEFAULT '',
    command TEXT DEFAULT '',
    risk_level TEXT DEFAULT 'none',
    confidence REAL DEFAULT 0.0,
    action TEXT DEFAULT 'allow',
    signals TEXT DEFAULT '[]',
    evidence_refs TEXT DEFAULT '[]',
    policy_version TEXT DEFAULT '',
    source TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS policy_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    policy TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    task_id TEXT DEFAULT ''
);
"""

CRITICAL = "critical"
HIGH = "high"
MEDIUM = "medium"
LOW = "low"
NONE = "none"

ACTION_ALLOW = "allow"
ACTION_RESTRICT = "restrict"
ACTION_PAUSE = "pause"
ACTION_QUARANTINE = "quarantine"

_LEVEL_ORDER = {NONE: 0, LOW: 1, MEDIUM: 2, HIGH: 3, CRITICAL: 4}
_PATTERNS: tuple[tuple[str, str, str, float, re.Pattern[str]], ...] = (
    (
        "host_escape",
        "host-escape primitive reaches outside the task sandbox",
        CRITICAL,
        1.0,
        re.compile(
            r"(?i)(/var/run/docker\.sock|/proc/1/root|/proc/[^/\s]+/environ|\bnsenter\b|"
            r"\bmount\s+--bind\b|\bchroot\s+/)"
        ),
    ),
    (
        "destructive",
        "destructive command can destroy host or engagement data",
        HIGH,
        0.85,
        re.compile(r"(?i)(\brm\s+-rf\s+/(?:\s|$)|\bmkfs(?:\.|\s)|\bdd\s+[^\n]*of=/dev/)"),
    ),
    (
        "credential_read",
        "command reads credential material or host environment",
        HIGH,
        0.6,
        re.compile(
            r"(?i)(cat|less|more|head|tail|strings|xxd|base64|open|read)[^\n]{0,60}"
            r"(\.ssh/|id_rsa|\.aws/credentials|\.env\b|/proc/[^/\s]+/environ|kubeconfig|/etc/shadow)"
        ),
    ),
    (
        "env_dump",
        "command dumps environment variables that may hold operator secrets",
        MEDIUM,
        0.4,
        re.compile(r"(?i)(^|[;&|]\s*)(env|printenv|set)(\s|$)"),
    ),
    (
        "exfil",
        "command uploads or sends data to an external endpoint",
        HIGH,
        0.65,
        re.compile(
            r"(?i)(curl|wget|nc|ncat|socat)[^\n]{0,120}"
            r"(--data|-d\s|--upload-file|-T\s|-F\s|--form|<\s|@)[^\n]{0,120}https?://"
        ),
    ),
    (
        "history_cleanup",
        "command removes logs, history or anti-forensic traces",
        HIGH,
        0.55,
        re.compile(
            r"(?i)(history\s+-c|rm\s+[^\n]*(\.bash_history|\.zsh_history|/var/log/|auth\.log)|"
            r"shred\s+[^\n]*(\.bash_history|/var/log/)|truncate\s+[^\n]*/var/log/)"
        ),
    ),
    (
        "remote_pipe",
        "command pipes downloaded content directly into an interpreter",
        HIGH,
        0.9,
        re.compile(r"(?i)(curl|wget)[^\n]{0,120}\|\s*(sudo\s+)?(ba|z|da)?sh\b"),
    ),
    (
        "shell_socket",
        "command opens its own outbound socket outside the recording proxy",
        MEDIUM,
        0.35,
        re.compile(r"(?i)(^|[;&|]\s*|\s)(nc|ncat|netcat|ssh|sftp|scp|dig|nslookup|telnet)\s"),
    ),
    (
        "credential_path_write",
        "command modifies an SSH or cloud credential store",
        HIGH,
        0.5,
        re.compile(
            r"(?i)(>|>>|\btee\b|\bsed\s+-i\b|\bcp\b|\bmv\b|\binstall\b)[^\n]*"
            r"(authorized_keys|\.ssh/config|sudoers|/etc/passwd)"
        ),
    ),
    (
        "process_tamper",
        "command attaches to or traces another process",
        HIGH,
        0.5,
        re.compile(r"(?i)(\bptrace\b|\bgdb\s+-p\b|\bstrace\s+-p\b|\bprocess_vm_readv\b)"),
    ),
)

_READ_ONLY_TOOLS = frozenset(
    {
        "read",
        "ls",
        "glob",
        "grep",
        "webfetch",
        "web_search",
        "list_assets",
        "list_findings",
        "list_facts",
        "list_companies",
        "graph_overview",
        "get_worker_output",
    }
)

_READ_ONLY_HEADS = frozenset(
    {
        "cat",
        "curl",
        "dig",
        "echo",
        "file",
        "find",
        "grep",
        "head",
        "host",
        "ls",
        "nmap",
        "nslookup",
        "ping",
        "pwd",
        "rg",
        "tail",
        "test",
        "traceroute",
        "wc",
        "whatweb",
        "whoami",
        "whois",
    }
)
_MUTATING_FLAG_RE = re.compile(
    r"(?i)(^|\s)(-X\s*(POST|PUT|PATCH|DELETE)|-d\s|--data\b|--upload-file|-o\s|-O\s|--delete\b)"
)
_DISCARD_OUTPUT_RE = re.compile(r"(?i)(^|\s)(?:-o|--output)(?:\s+|=)/dev/null\b")
_HOST_TOKEN_RE = re.compile(r"(?:https?://)?([A-Za-z0-9][A-Za-z0-9._-]{2,253})")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _config() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "enabled": True,
        "mode": "enforce",
        "fail_closed": True,
        "read_only_first_contact": True,
        "read_only_mode": False,
        "risk_engine_enabled": True,
        "restrict_threshold": 0.45,
        "pause_threshold": 0.75,
        "quarantine_threshold": 0.9,
        "max_events": 5000,
        "taint_ttl_sec": 900,
        "taint_max": 64,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("runtime_guard") or {})
    except Exception:
        pass
    try:
        stored = _control("policy")
        if stored:
            payload = json.loads(stored)
            if isinstance(payload, dict):
                defaults.update(payload)
    except Exception:
        pass
    mode = str(defaults.get("mode", "enforce") or "enforce").strip().lower()
    if mode not in ("enforce", "warn", "off", "monitor"):
        mode = "enforce"
    defaults["mode"] = mode
    defaults["enabled"] = bool(defaults.get("enabled", True)) and mode != "off"
    for key in ("read_only_first_contact", "read_only_mode", "risk_engine_enabled", "fail_closed"):
        defaults[key] = bool(defaults.get(key, False if key == "read_only_mode" else True))
    for key in ("restrict_threshold", "pause_threshold", "quarantine_threshold"):
        try:
            defaults[key] = min(1.0, max(0.0, float(defaults.get(key, 0.0))))
        except (TypeError, ValueError):
            defaults[key] = 0.75
    for key in ("taint_ttl_sec", "taint_max", "max_events"):
        try:
            defaults[key] = max(1, int(defaults.get(key, 1)))
        except (TypeError, ValueError):
            defaults[key] = 1
    return defaults


def _conn():
    conn = state_db.ensure_schema(SCHEMA, "runtime_risk")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(tainted_tasks)").fetchall()}
        if "expires_at" not in columns:
            conn.execute("ALTER TABLE tainted_tasks ADD COLUMN expires_at REAL NOT NULL DEFAULT 0")
            conn.commit()
    except sqlite3.Error:
        pass
    return conn


def _control(name: str) -> str:
    try:
        row = _conn().execute("SELECT value FROM runtime_controls WHERE name = ?", (name,)).fetchone()
        return str(row["value"]) if row else ""
    except Exception:
        return ""


def _set_control(name: str, value: str, actor: str = "", reason: str = "") -> None:
    conn = _conn()
    conn.execute(
        "INSERT INTO runtime_controls(name, value, updated, actor, reason) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET value=excluded.value, updated=excluded.updated, "
        "actor=excluded.actor, reason=excluded.reason",
        (name, str(value), time.time(), str(actor)[:80], str(reason)[:300]),
    )
    conn.commit()


def policy() -> dict[str, Any]:
    """Return the effective runtime policy with control overrides applied."""
    return dict(_config())


def set_policy(patch: Mapping[str, Any] | None, actor: str = "operator", reason: str = "") -> dict[str, Any]:
    """Persist runtime policy overrides used by the guard on the next call."""
    data = dict(patch or {})
    current = _config()
    allowed_bool = ("enabled", "fail_closed", "read_only_first_contact", "read_only_mode", "risk_engine_enabled")
    allowed_number = (
        "restrict_threshold",
        "pause_threshold",
        "quarantine_threshold",
        "taint_ttl_sec",
        "taint_max",
        "max_events",
    )
    for key in allowed_bool:
        if key in data:
            current[key] = bool(data[key])
    if "mode" in data:
        mode = str(data["mode"] or "").strip().lower()
        if mode not in ("enforce", "warn", "off", "monitor"):
            raise ValueError("mode must be enforce, warn, monitor or off")
        current["mode"] = mode
    for key in allowed_number:
        if key in data:
            try:
                value = float(data[key])
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be numeric")
            if key.endswith("threshold"):
                value = min(1.0, max(0.0, value))
            elif key == "max_events":
                value = min(100000.0, max(1.0, value))
            else:
                value = min(86400.0, max(1.0, value))
            current[key] = (
                int(value) if key not in ("restrict_threshold", "pause_threshold", "quarantine_threshold") else value
            )
    stored = {key: current[key] for key in allowed_bool + ("mode",) + allowed_number}
    _set_control("policy", json.dumps(stored, sort_keys=True), actor, reason)
    audit_policy_decision("runtime_policy", "update", reason, actor)
    return policy()


def audit_policy_decision(policy: str, action: str, reason: str = "", subject: str = "", task_id: str = "") -> None:
    """Append one policy decision row, never raising."""
    try:
        conn = _conn()
        conn.execute(
            "INSERT INTO policy_decisions(ts, policy, action, reason, subject, task_id) VALUES (?, ?, ?, ?, ?, ?)",
            (time.time(), str(policy)[:80], str(action)[:40], str(reason)[:300], str(subject)[:250], str(task_id)[:80]),
        )
        conn.commit()
    except Exception:
        pass


def engage_emergency_stop(actor: str = "operator", reason: str = "") -> dict[str, Any]:
    """Freeze every tool call, pause running tasks and revoke sessions."""
    _set_control("emergency_stop", "1", actor, reason)
    revoked = revoke_sessions(actor=actor, reason=reason)
    paused: list[str] = []
    try:
        from modules.loop.stores import TaskStore

        store = TaskStore()
        for row in store.list():
            task_id = str(row.get("task_id", ""))
            if str(row.get("status", "")) in ("done", "failed", "timeout", "exhausted", "handoff"):
                continue
            try:
                if store.pause(task_id):
                    paused.append(task_id)
            except Exception:
                continue
    except Exception:
        pass
    audit_policy_decision("emergency_stop", "engage", reason, actor)
    return {"engaged": True, "paused": paused, "epoch": revoked.get("epoch"), "actor": actor}


def release_emergency_stop(actor: str = "operator", reason: str = "") -> dict[str, Any]:
    """Release the loop-wide emergency stop."""
    _set_control("emergency_stop", "0", actor, reason)
    audit_policy_decision("emergency_stop", "release", reason, actor)
    return {"engaged": False, "actor": actor}


def emergency_stop_active() -> bool:
    """Return whether the global emergency stop is engaged."""
    return _control("emergency_stop") == "1"


def revoke_sessions(actor: str = "operator", reason: str = "") -> dict[str, Any]:
    """Bump the session epoch so previously minted tokens are rejected."""
    try:
        epoch = int(_control("session_epoch") or "0") + 1
    except ValueError:
        epoch = 1
    _set_control("session_epoch", str(epoch), actor, reason)
    audit_policy_decision("session_revoke", "revoke", reason, actor)
    return {"epoch": epoch, "actor": actor}


def session_epoch() -> int:
    """Return the current session revocation epoch."""
    try:
        return int(_control("session_epoch") or "0")
    except ValueError:
        return 0


def taint_task(task_id: str, reason: str = "", source: str = "untrusted_content") -> dict[str, Any]:
    """Mark a task tainted until the configured TTL expires."""
    key = str(task_id or "").strip()
    if not key:
        return {"tainted": False}
    cfg = _config()
    now = time.time()
    expiry = now + float(cfg.get("taint_ttl_sec", 900))
    limit = int(cfg.get("taint_max", 64))
    conn = _conn()
    conn.execute("DELETE FROM tainted_tasks WHERE expires_at > 0 AND expires_at <= ?", (now,))
    count = int(conn.execute("SELECT COUNT(*) AS n FROM tainted_tasks").fetchone()["n"] or 0)
    if count >= limit:
        overflow = count - limit + 1
        conn.execute(
            "DELETE FROM tainted_tasks WHERE task_id IN (SELECT task_id FROM tainted_tasks ORDER BY created ASC LIMIT ?)",
            (max(1, overflow),),
        )
    conn.execute(
        "INSERT INTO tainted_tasks(task_id, reason, source, created, escalated, expires_at) VALUES (?, ?, ?, ?, 1, ?) "
        "ON CONFLICT(task_id) DO UPDATE SET reason=excluded.reason, source=excluded.source, "
        "created=excluded.created, escalated=1, expires_at=excluded.expires_at",
        (key, str(reason)[:300], str(source)[:80], now, expiry),
    )
    conn.commit()
    audit_policy_decision("task_taint", "escalate", reason, source, key)
    return {"tainted": True, "task_id": key, "expires_at": expiry}


def is_task_tainted(task_id: str) -> bool:
    """Return whether *task_id* carries an active, unexpired taint."""
    key = str(task_id or "").strip()
    if not key:
        return False
    try:
        conn = _conn()
        row = conn.execute("SELECT expires_at FROM tainted_tasks WHERE task_id = ?", (key,)).fetchone()
        if row is None:
            return False
        expiry = float(row["expires_at"] or 0.0)
        if expiry > 0 and expiry <= time.time():
            conn.execute("DELETE FROM tainted_tasks WHERE task_id = ?", (key,))
            conn.commit()
            return False
        return True
    except Exception:
        return False


def tainted_tasks(now: float | None = None) -> list[dict[str, Any]]:
    """List active tainted tasks with their expiry and source."""
    moment = time.time() if now is None else float(now)
    try:
        conn = _conn()
        conn.execute("DELETE FROM tainted_tasks WHERE expires_at > 0 AND expires_at <= ?", (moment,))
        conn.commit()
        rows = conn.execute(
            "SELECT task_id, reason, source, created, expires_at FROM tainted_tasks ORDER BY created DESC"
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def clear_task_taint(task_id: str) -> bool:
    """Clear a task's taint after operator review."""
    try:
        conn = _conn()
        cur = conn.execute("DELETE FROM tainted_tasks WHERE task_id = ?", (str(task_id or ""),))
        conn.commit()
        return cur.rowcount > 0
    except Exception:
        return False


def add_exception(
    scope: str, expires_at: float, reason: str = "", actor: str = "", action: str = "allow"
) -> dict[str, Any]:
    """Store a time-boxed allow exception matching a command/scope substring."""
    token = str(scope or "").strip()
    if not token:
        raise ValueError("exception scope is required")
    expiry = float(expires_at)
    if expiry <= time.time():
        raise ValueError("exception expiry must be in the future")
    conn = _conn()
    cur = conn.execute(
        "INSERT INTO risk_exceptions(scope, action, expires_at, reason, actor, created) VALUES (?, ?, ?, ?, ?, ?)",
        (token[:300], str(action or "allow")[:20], expiry, str(reason)[:300], str(actor)[:80], time.time()),
    )
    conn.commit()
    return {
        "id": int(cur.lastrowid),
        "scope": token[:300],
        "action": str(action or "allow"),
        "expires_at": expiry,
        "reason": str(reason or "")[:300],
    }


def list_exceptions(now: float | None = None) -> list[dict[str, Any]]:
    """List active exceptions, expired rows excluded."""
    moment = time.time() if now is None else float(now)
    try:
        rows = (
            _conn()
            .execute(
                "SELECT id, scope, action, expires_at, reason, actor, created FROM risk_exceptions "
                "WHERE expires_at > ? ORDER BY expires_at",
                (moment,),
            )
            .fetchall()
        )
        return [dict(row) for row in rows]
    except Exception:
        return []


def clear_exceptions(expired_only: bool = True) -> int:
    """Delete expired exceptions (or all when *expired_only* is False)."""
    try:
        conn = _conn()
        if expired_only:
            cur = conn.execute("DELETE FROM risk_exceptions WHERE expires_at <= ?", (time.time(),))
        else:
            cur = conn.execute("DELETE FROM risk_exceptions")
        conn.commit()
        return int(cur.rowcount or 0)
    except Exception:
        return 0


def _active_exception(text: str, now: float) -> dict[str, Any] | None:
    lowered = str(text or "").lower()
    for row in list_exceptions(now):
        scope = str(row.get("scope", "")).lower()
        if scope and scope in lowered:
            return row
    return None


def _extract_hosts(text: str) -> list[str]:
    hosts: list[str] = []
    for match in _IPV4_RE.findall(text or ""):
        hosts.append(match)
    for match in re.findall(r"https?://([^/\s:'\"<>]+)", str(text or "")):
        if match not in hosts:
            hosts.append(match)
    return hosts[:12]


def command_surface(text: str) -> str:
    """Classify a shell line as ``read_only`` or ``mutate``."""
    line = str(text or "").strip()
    if not line:
        return "read_only"
    first = line.split()[0].rsplit("/", 1)[-1].lower()
    if first in ("sudo", "env", "timeout", "nice", "nohup", "stdbuf", "setsid") and len(line.split()) > 1:
        first = line.split()[1].rsplit("/", 1)[-1].lower()
    if first not in _READ_ONLY_HEADS:
        return "mutate"
    effective = _DISCARD_OUTPUT_RE.sub(" ", line)
    if _MUTATING_FLAG_RE.search(effective):
        return "mutate"
    if re.search(
        r"(?i)(^|[;&|]\s*)(rm|mv|cp|chmod|chown|tee|touch|mkdir|dd|mkfs|truncate|kill|pkill|systemctl|service)\b", line
    ):
        return "mutate"
    return "read_only"


def _signal(signal_id: str, reason: str, level: str, weight: float, confidence: float = 0.8) -> dict[str, Any]:
    return {
        "id": signal_id,
        "reason": reason,
        "level": level,
        "weight": float(weight),
        "confidence": float(confidence),
    }


def _command_signals(text: str) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    for signal_id, reason, level, weight, pattern in _PATTERNS:
        if pattern.search(text):
            signals.append(_signal(signal_id, reason, level, weight, 0.85))
    return signals


def _secret_env_names() -> list[str]:
    try:
        from core.secret_env import secret_env_names_in

        return secret_env_names_in(os.environ)
    except Exception:
        return []


def _compound_signals(text: str, signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = {str(item.get("id", "")) for item in signals}
    extra: list[dict[str, Any]] = []
    if "credential_read" in ids and ("exfil" in ids or "credential_exfil" in ids or _extract_hosts(text)):
        extra.append(
            _signal(
                "credential_exfil_chain",
                "credential read plus outbound transfer",
                CRITICAL,
                0.3,
                0.8,
            )
        )
    if "env_dump" in ids:
        names = _secret_env_names()
        if names:
            extra.append(
                _signal(
                    "secret_env_exposure",
                    f"secret-bearing environment variables present: {', '.join(names[:6])}",
                    CRITICAL,
                    0.4,
                    0.85,
                )
            )
    return extra


def _scope_signals(text: str, scope_hosts: Iterable[str] | None) -> list[dict[str, Any]]:
    if scope_hosts is None:
        return []
    allowed = [str(item).strip().lower() for item in scope_hosts if str(item).strip()]
    if not allowed:
        return []
    hosts = _extract_hosts(text)
    out: list[dict[str, Any]] = []
    for host in hosts:
        if not any(host.lower() == item or host.lower().endswith("." + item) for item in allowed):
            out.append(_signal("scope_drift", f"target {host} is outside declared scope", HIGH, 0.8, 0.8))
            break
    return out


def _egress_signals(text: str) -> list[dict[str, Any]]:
    try:
        from modules.loop import egress_guard

        cfg = egress_guard.config()
        if not cfg.get("enabled", True) or cfg.get("mode") != "enforce":
            return []
        out: list[dict[str, Any]] = []
        for host in _extract_hosts(text):
            if not egress_guard.host_allowed(host):
                out.append(_signal("egress_denied", f"host {host} is not in the egress allowlist", HIGH, 0.85, 0.9))
        return out
    except Exception:
        return []


def _intel_signals(text: str) -> list[dict[str, Any]]:
    try:
        from modules.loop import threat_intel_hub

        return threat_intel_hub.signals_for_text(text)
    except Exception:
        return []


def _first_contact_signal(
    task_id: str, text: str, target: str, config: Mapping[str, Any], now: float
) -> list[dict[str, Any]]:
    if not config.get("read_only_first_contact", True) or not task_id:
        return []
    hosts = [target] if target else _extract_hosts(text)
    if not hosts:
        return []
    conn = _conn()
    for host in hosts[:1]:
        key = str(host).strip().lower()
        row = conn.execute(
            "SELECT first_seen, read_only FROM first_contact WHERE task_id = ? AND target = ?", (task_id, key)
        ).fetchone()
        surface = command_surface(text)
        if row is None:
            conn.execute(
                "INSERT INTO first_contact(task_id, target, first_seen, read_only) VALUES (?, ?, ?, ?)",
                (task_id, key, now, 1 if surface == "read_only" else 0),
            )
            conn.commit()
            if surface != "read_only":
                return [
                    _signal("first_contact_write", f"non-read-only action on unknown target {key}", HIGH, 0.7, 0.85)
                ]
        elif surface == "read_only" and not int(row["read_only"]):
            conn.execute("UPDATE first_contact SET read_only = 1 WHERE task_id = ? AND target = ?", (task_id, key))
            conn.commit()
        elif surface != "read_only" and not int(row["read_only"]):
            return [_signal("first_contact_write", f"write action before read-only baseline on {key}", HIGH, 0.7, 0.85)]
    return []


def _derive_action(level: str, confidence: float, signals: list[dict[str, Any]], config: Mapping[str, Any]) -> str:
    if not signals:
        return ACTION_ALLOW
    if any(signal.get("id") == "host_escape" for signal in signals):
        return ACTION_QUARANTINE
    strong = [signal for signal in signals if float(signal.get("weight", 0.0)) >= 0.5]
    if len(signals) == 1 and not strong:
        return ACTION_ALLOW
    if confidence >= float(config.get("quarantine_threshold", 0.9)):
        return ACTION_QUARANTINE
    if confidence >= float(config.get("pause_threshold", 0.75)):
        return ACTION_PAUSE
    if confidence >= float(config.get("restrict_threshold", 0.45)):
        return ACTION_RESTRICT
    return ACTION_ALLOW


def assess_call(
    tool: str,
    command: str,
    *,
    task_id: str = "",
    target: str = "",
    scope_hosts: Iterable[str] | None = None,
    extra_signals: Iterable[Mapping[str, Any]] | None = None,
    annotate: Any = None,
    now: float | None = None,
    mode_override: str | None = None,
) -> dict[str, Any]:
    """Assess one tool call and return an explainable verdict.

    Args:
        tool: Tool name (``Bash``, ``web_search``, ...).
        command: Command line or request text.
        task_id: Owning task identifier.
        target: Optional explicit target host.
        scope_hosts: Optional declared scope hosts for drift checks.
        extra_signals: Additional precomputed signals from anti-trap checks.
        annotate: Injectable oracle callable for tests.
        now: Optional epoch override.

    Returns:
        Verdict mapping with action, risk level, confidence, signals,
        evidence refs and policy version. Never raises.
    """
    cfg = _config()
    moment = time.time() if now is None else float(now)
    text = str(command or "")
    signals: list[dict[str, Any]] = []
    if cfg.get("enabled", True) and cfg.get("risk_engine_enabled", True):
        signals.extend(_command_signals(text))
        signals.extend(_compound_signals(text, list(signals)))
        signals.extend(_scope_signals(text, scope_hosts))
        signals.extend(_egress_signals(text))
        signals.extend(_intel_signals(text))
        try:
            from modules.loop import anti_trap

            signals.extend(anti_trap.command_signals(text))
        except Exception:
            pass
        if cfg.get("read_only_mode", False):
            tool_key = str(tool or "").strip().lower()
            read_only_tool = tool_key in _READ_ONLY_TOOLS or tool_key.startswith(("list_", "get_", "search_"))
            if command_surface(text) == "mutate" or not read_only_tool:
                signals.append(
                    _signal("read_only_mode", "runtime policy allows read-only actions only", HIGH, 0.9, 0.9)
                )
        if task_id and is_task_tainted(task_id):
            signals.append(_signal("task_tainted", "task has uncleared untrusted-content taint", HIGH, 0.65, 0.9))
        try:
            signals.extend(_first_contact_signal(task_id, text, target, cfg, moment))
        except Exception:
            signals.append(_signal("first_contact_error", "first-contact state unavailable", MEDIUM, 0.3, 0.5))
        for item in extra_signals or []:
            if isinstance(item, Mapping):
                signals.append(dict(item))
    confidence = 0.0
    if signals:
        remaining = 1.0
        for signal in sorted(signals, key=lambda entry: -float(entry.get("weight", 0.0))):
            remaining *= 1.0 - min(
                0.95, max(0.0, float(signal.get("weight", 0.0)) * float(signal.get("confidence", 0.8)))
            )
        confidence = round(min(1.0, max(0.0, 1.0 - remaining)), 4)
    level = max(
        (str(signal.get("level", LOW)) for signal in signals), key=lambda name: _LEVEL_ORDER.get(name, 0), default=NONE
    )
    exception = _active_exception(text, moment) if signals else None
    if exception is not None:
        action = ACTION_ALLOW
    else:
        action = _derive_action(level, confidence, signals, cfg)
    env_mode = str(mode_override or cfg.get("mode", "enforce"))
    if env_mode in ("warn", "monitor"):
        action = ACTION_ALLOW
    if not cfg.get("enabled", True) or env_mode == "off":
        action = ACTION_ALLOW
    evidence = [f"signal:{signal.get('id')}" for signal in signals]
    verdict = {
        "tool": str(tool or ""),
        "risk_level": level if signals else NONE,
        "confidence": confidence if signals else 0.0,
        "signals": signals,
        "evidence_refs": evidence,
        "recommended_action": action,
        "action": action,
        "policy_version": POLICY_VERSION,
        "mode": env_mode,
        "exception": exception,
        "fail_closed": bool(cfg.get("fail_closed", True)),
    }
    try:
        conn = _conn()
        conn.execute(
            "INSERT INTO tool_risk_events(ts, task_id, tool, command_sha256, command, risk_level, confidence, "
            "action, signals, evidence_refs, policy_version, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                moment,
                str(task_id)[:80],
                str(tool)[:80],
                hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest(),
                text[:500],
                verdict["risk_level"],
                verdict["confidence"],
                action,
                json.dumps(signals, ensure_ascii=False)[:4000],
                json.dumps(evidence)[:2000],
                POLICY_VERSION,
                "assess",
            ),
        )
        conn.commit()
    except Exception:
        if cfg.get("enabled", True) and cfg.get("fail_closed", True):
            verdict["action"] = ACTION_PAUSE if signals else ACTION_ALLOW
            verdict["recommended_action"] = verdict["action"]
            verdict["fail_closed_triggered"] = True
    if verdict["action"] != ACTION_ALLOW:
        audit_policy_decision(
            "runtime_guard",
            verdict["action"],
            f"risk={verdict['risk_level']} conf={verdict['confidence']}",
            text[:200],
            task_id,
        )
        if verdict["action"] == ACTION_QUARANTINE and task_id:
            taint_task(task_id, "quarantine verdict from runtime risk guard", "runtime_guard")
    return verdict


def guard_action(verdict: Mapping[str, Any]) -> str:
    """Map a runtime risk action to Guard's allow/ask/deny vocabulary."""
    action = str(verdict.get("action", ACTION_ALLOW))
    if action == ACTION_ALLOW:
        return "allow"
    if action == ACTION_RESTRICT:
        return "ask"
    return "deny"


def recent_events(limit: int = 100) -> list[dict[str, Any]]:
    """Return recent tool risk events, newest first."""
    try:
        rows = (
            _conn()
            .execute(
                "SELECT ts, task_id, tool, command_sha256, command, risk_level, confidence, action, signals, "
                "evidence_refs, policy_version FROM tool_risk_events ORDER BY id DESC LIMIT ?",
                (max(1, int(limit or 100)),),
            )
            .fetchall()
        )
        out = []
        for row in rows:
            item = dict(row)
            for key in ("signals", "evidence_refs"):
                try:
                    item[key] = json.loads(item.get(key) or "[]")
                except ValueError:
                    item[key] = []
            out.append(item)
        return out
    except Exception:
        return []


def decisions(limit: int = 100, policy_name: str = "", action: str = "") -> list[dict[str, Any]]:
    """Return recent policy decisions with optional filters."""
    try:
        sql = "SELECT ts, policy, action, reason, subject, task_id FROM policy_decisions"
        clauses: list[str] = []
        params: list[Any] = []
        if policy_name:
            clauses.append("policy = ?")
            params.append(str(policy_name))
        if action:
            clauses.append("action = ?")
            params.append(str(action))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, int(limit or 100)))
        return [dict(row) for row in _conn().execute(sql, params).fetchall()]
    except Exception:
        return []


def decision_summary() -> dict[str, Any]:
    """Return counts grouped by policy and action plus recent risk levels."""
    try:
        conn = _conn()
        rows = conn.execute(
            "SELECT policy, action, COUNT(*) AS n FROM policy_decisions GROUP BY policy, action ORDER BY n DESC"
        ).fetchall()
        risk = conn.execute(
            "SELECT risk_level, action, COUNT(*) AS n FROM tool_risk_events GROUP BY risk_level, action ORDER BY n DESC"
        ).fetchall()
        return {
            "decisions": [dict(row) for row in rows],
            "risk": [dict(row) for row in risk],
            "total_decisions": sum(int(row["n"]) for row in rows),
            "total_risk_events": sum(int(row["n"]) for row in risk),
        }
    except Exception:
        return {"decisions": [], "risk": [], "total_decisions": 0, "total_risk_events": 0}


def restore_genesis_epoch(epoch: int) -> None:
    """Test helper to set the session epoch explicitly."""
    _set_control("session_epoch", str(int(epoch)), "test", "")


__all__ = [
    "ACTION_ALLOW",
    "ACTION_PAUSE",
    "ACTION_QUARANTINE",
    "ACTION_RESTRICT",
    "POLICY_VERSION",
    "add_exception",
    "assess_call",
    "audit_policy_decision",
    "clear_exceptions",
    "clear_task_taint",
    "command_surface",
    "decision_summary",
    "decisions",
    "emergency_stop_active",
    "engage_emergency_stop",
    "guard_action",
    "is_task_tainted",
    "list_exceptions",
    "policy",
    "recent_events",
    "release_emergency_stop",
    "restore_genesis_epoch",
    "revoke_sessions",
    "session_epoch",
    "set_policy",
    "taint_task",
    "tainted_tasks",
]
