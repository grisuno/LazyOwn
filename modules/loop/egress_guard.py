"""Outbound egress allowlist for the autonomous loop.

A host is allowed when the configured allowlist matches it exactly, by a
``.suffix`` domain suffix, by IP, by CIDR, or when the catch-all ``*`` entry is
present. In ``enforce`` mode a non-matching host is refused before any dial and
the refusal is recorded as a policy decision in the shared loop database.
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
from collections.abc import Iterable
from typing import Any

from modules.loop import state_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS egress_refusals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    host TEXT NOT NULL,
    port INTEGER DEFAULT 0,
    reason TEXT DEFAULT '',
    source TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS egress_policy (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    value TEXT NOT NULL,
    updated REAL NOT NULL,
    actor TEXT DEFAULT '',
    reason TEXT DEFAULT ''
);
"""

_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_NON_PROXY_RE = re.compile(
    r"(?i)(^|[;&|]\s*|\s)(nc|ncat|netcat|ssh|sftp|scp|dig|nslookup|telnet|openssl\s+s_client)\s"
)
CATCH_ALL = "*"


def _config() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "enabled": True,
        "mode": "monitor",
        "allowlist": ["*"],
        "ports": [],
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("egress_guard") or {})
    except Exception:
        pass
    try:
        conn = state_db.ensure_schema(SCHEMA, "egress_guard")
        row = conn.execute("SELECT value FROM egress_policy WHERE id = 1").fetchone()
        if row is not None:
            stored = json.loads(row["value"])
            if isinstance(stored, dict):
                defaults.update(stored)
    except Exception:
        pass
    enabled = bool(defaults.get("enabled", True))
    mode = str(defaults.get("mode", "monitor") or "monitor").strip().lower()
    if mode not in ("enforce", "monitor", "off"):
        mode = "monitor"
    raw = defaults.get("allowlist") or []
    if isinstance(raw, str):
        raw = [item.strip() for item in raw.split(",") if item.strip()]
    ports_raw = defaults.get("ports") or []
    if isinstance(ports_raw, str):
        ports_raw = [item.strip() for item in ports_raw.split(",") if item.strip()]
    ports: list[int] = []
    for item in ports_raw:
        try:
            port = int(item)
        except (TypeError, ValueError):
            continue
        if 0 < port <= 65535 and port not in ports:
            ports.append(port)
    defaults["enabled"] = enabled
    defaults["mode"] = mode
    defaults["allowlist"] = [str(item).strip() for item in raw if str(item).strip()]
    defaults["ports"] = ports
    return defaults


def _host_matches(host: str, pattern: str) -> bool:
    candidate = str(host or "").strip().strip("[]").lower().rstrip(".")
    rule = str(pattern or "").strip().lower()
    if not candidate or not rule:
        return False
    if rule == "*":
        return True
    if rule.startswith("."):
        return candidate.endswith(rule) or candidate == rule[1:]
    if "/" in rule:
        try:
            network = ipaddress.ip_network(rule, strict=False)
            address = ipaddress.ip_address(candidate)
            return address in network
        except ValueError:
            return False
    if candidate == rule:
        return True
    try:
        return ipaddress.ip_address(candidate) == ipaddress.ip_address(rule)
    except ValueError:
        return candidate.endswith("." + rule) and rule.count(".") >= 1


def host_allowed(host: str, allowlist: Iterable[str] | None = None) -> bool:
    """Return whether *host* matches the allowlist.

    Args:
        host: Target hostname or IP literal.
        allowlist: Optional explicit patterns; resolved from config when None.

    Returns:
        True when at least one pattern matches; an empty allowlist denies.
    """
    candidate = str(host or "").strip().strip("[]")
    if not candidate or not _HOST_RE.match(candidate):
        return False
    patterns = list(allowlist) if allowlist is not None else list(_config().get("allowlist") or [])
    return any(_host_matches(candidate, pattern) for pattern in patterns)


def _record_refusal(host: str, port: int, reason: str, source: str) -> None:
    try:
        conn = state_db.ensure_schema(SCHEMA, "egress_guard")
        conn.execute(
            "INSERT INTO egress_refusals(ts, host, port, reason, source) VALUES (?, ?, ?, ?, ?)",
            (time.time(), str(host)[:250], int(port or 0), str(reason)[:300], str(source)[:80]),
        )
        conn.commit()
    except Exception:
        pass


def check_host(host: str, *, port: int = 0, source: str = "", allowlist: Iterable[str] | None = None) -> dict[str, Any]:
    """Evaluate one outbound host against the allowlist.

    Args:
        host: Destination hostname or IP.
        port: Destination port for the audit row.
        source: Caller label (proxy, shell, web_search...).
        allowlist: Optional explicit patterns.

    Returns:
        Mapping with ``allowed``, ``mode``, ``host``, ``reason`` and
        ``enforced`` (True only when the denial is active).
    """
    cfg = _config()
    mode = str(cfg.get("mode", "monitor"))
    allowed = host_allowed(host, allowlist)
    if not cfg.get("enabled", True) or mode == "off":
        return {"allowed": True, "enforced": False, "mode": mode, "host": host, "reason": "egress guard disabled"}
    if allowed:
        ports = cfg.get("ports") or []
        if ports and int(port or 0) > 0 and int(port) not in ports:
            reason = "port not in egress allowlist"
            _record_refusal(host, int(port), reason, source)
            enforced = mode == "enforce"
            verdict = {
                "allowed": not enforced,
                "enforced": enforced,
                "mode": mode,
                "host": host,
                "port": int(port),
                "reason": reason,
                "action": "deny" if enforced else "allow",
            }
            _audit_policy("deny" if enforced else "allow", reason, f"{host}:{port}")
            return verdict
        return {"allowed": True, "enforced": False, "mode": mode, "host": host, "reason": "allowlisted"}
    reason = "host not in egress allowlist"
    _record_refusal(host, port, reason, source)
    enforced = mode == "enforce"
    verdict = {
        "allowed": not enforced,
        "enforced": enforced,
        "mode": mode,
        "host": host,
        "reason": reason,
        "action": "deny" if enforced else "allow",
    }
    try:
        from modules.loop import runtime_risk

        if hasattr(runtime_risk, "audit_policy_decision"):
            runtime_risk.audit_policy_decision("egress", "deny" if enforced else "allow", reason, str(host))
    except Exception:
        pass
    return verdict


def _audit_policy(action: str, reason: str, subject: str = "") -> None:
    try:
        from modules.loop import runtime_risk

        if hasattr(runtime_risk, "audit_policy_decision"):
            runtime_risk.audit_policy_decision("egress", action, reason, str(subject))
    except Exception:
        pass


def allows_all(cfg: dict[str, Any] | None = None) -> bool:
    """Return whether the allowlist contains the catch-all entry."""
    active = cfg if cfg is not None else _config()
    return CATCH_ALL in [str(item).strip() for item in (active.get("allowlist") or [])]


def enforcing() -> bool:
    """Return whether the egress guard actively denies non-allowlisted egress."""
    cfg = _config()
    return bool(cfg.get("enabled", True)) and str(cfg.get("mode", "monitor")) == "enforce"


def uses_non_proxy_egress(command: str) -> bool:
    """Return whether a shell command dials its own sockets outside the proxy."""
    return bool(_NON_PROXY_RE.search(str(command or "")))


def set_config(patch: dict[str, Any] | None, actor: str = "operator", reason: str = "") -> dict[str, Any]:
    """Persist egress policy overrides used by proxy and guard immediately."""
    data = dict(patch or {})
    current = _config()
    if "enabled" in data:
        current["enabled"] = bool(data["enabled"])
    if "mode" in data:
        mode = str(data["mode"] or "").strip().lower()
        if mode not in ("enforce", "monitor", "off"):
            raise ValueError("mode must be enforce, monitor or off")
        current["mode"] = mode
    if "allowlist" in data:
        raw = data.get("allowlist") or []
        if isinstance(raw, str):
            raw = [item.strip() for item in raw.split(",") if item.strip()]
        current["allowlist"] = [str(item).strip() for item in raw if str(item).strip()]
    if "ports" in data:
        raw_ports = data.get("ports") or []
        if isinstance(raw_ports, str):
            raw_ports = [item.strip() for item in raw_ports.split(",") if item.strip()]
        ports: list[int] = []
        for item in raw_ports:
            try:
                port = int(item)
            except (TypeError, ValueError):
                raise ValueError("ports must be integers")
            if port <= 0 or port > 65535:
                raise ValueError("port out of range")
            if port not in ports:
                ports.append(port)
        current["ports"] = ports
    stored = {key: current[key] for key in ("enabled", "mode", "allowlist", "ports")}
    try:
        conn = state_db.ensure_schema(SCHEMA, "egress_guard")
        conn.execute(
            "INSERT INTO egress_policy(id, value, updated, actor, reason) VALUES (1, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET value=excluded.value, updated=excluded.updated, "
            "actor=excluded.actor, reason=excluded.reason",
            (json.dumps(stored, sort_keys=True), time.time(), str(actor)[:80], str(reason)[:300]),
        )
        conn.commit()
    except Exception as exc:
        raise ValueError(f"cannot store egress policy: {str(exc)[:120]}")
    _audit_policy("update", reason, actor)
    return _config()


def refusals(limit: int = 100) -> list[dict[str, Any]]:
    """Return recent egress refusals, newest first."""
    try:
        conn = state_db.ensure_schema(SCHEMA, "egress_guard")
        rows = conn.execute(
            "SELECT ts, host, port, reason, source FROM egress_refusals ORDER BY id DESC LIMIT ?",
            (max(1, int(limit or 100)),),
        ).fetchall()
        return [dict(row) for row in rows]
    except Exception:
        return []


def config() -> dict[str, Any]:
    """Return the resolved egress guard configuration."""
    return _config()


__all__ = [
    "CATCH_ALL",
    "allows_all",
    "check_host",
    "config",
    "enforcing",
    "host_allowed",
    "refusals",
    "set_config",
    "uses_non_proxy_egress",
]
