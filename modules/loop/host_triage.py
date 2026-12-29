"""Read-only host triage for suspected LazyOwn autonomous-loop activity.

The helper answers "did LazyOwn run here?" from local artifacts without
opening sockets or spawning subprocesses: listening sockets come from
``/proc/net/tcp`` (or a supplied listing), host artifacts from the configured
sessions tree, log markers from supplied files, and proxy/CA injection from
``/proc/*/environ`` or a supplied process-environment dump. Every finding is a
triage lead with an honest caveat; absence is not a clean bill of health.
"""

from __future__ import annotations

import gzip
import ipaddress
import os
import shutil
import struct
import tempfile
from pathlib import Path
from typing import Any

from core.errors import SecurityViolation
from core.paths import realpath_within_base

PROXY_ENV_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
CA_ENV_VARS = ("SSL_CERT_FILE", "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO", "NODE_EXTRA_CA_CERTS")
CA_BASENAMES = ("mitmproxy-ca-cert.pem", "lazy_proxy_ca.pem", "ca.crt")
LOG_MARKERS: tuple[tuple[str, str, str], ...] = (
    ("[lazytaint]", "prompt-injection taint warning marker", "high"),
    ("UNTRUSTED_DATA-", "loop untrusted-data fence marker", "medium"),
    ("guard_audit.jsonl", "loop runtime guard audit log reference", "high"),
    ("deception_alerts.jsonl", "deception alert ledger reference", "high"),
    ("lazy_external_service.py", "external ARTEX-Ultra service wrapper launch", "medium"),
    ("artex_ultra", "external ARTEX-Ultra integration marker", "medium"),
)
HOST_ARTIFACTS: tuple[tuple[str, str, str], ...] = (
    ("loop_state.db", "loop SQLite state (claims, risk budget, events, notifications)", "high"),
    ("deception_alerts.jsonl", "deception alert ledger", "high"),
    ("world_model.json", "campaign world model", "medium"),
    ("world_model.json.encrypted", "encrypted campaign world model", "medium"),
    ("lazy/hebb.sqlite", "inter-agent LazyHebb memory database", "medium"),
    ("lazy", "loop working store directory", "low"),
    ("traffic", "recording proxy capture directory", "medium"),
)
_SCHEMA_TABLES = (
    "swarm_claims",
    "risk_events",
    "rbac_accounts",
    "ti_feeds",
    "notify_channels",
    "engine_events",
    "worker_messages",
)


def _finding(check: str, severity: str, title: str, detail: str, caveat: str, evidence: str = "") -> dict[str, Any]:
    return {
        "check": check,
        "severity": severity,
        "title": title,
        "detail": detail,
        "caveat": caveat,
        "evidence": evidence,
    }


_HOST_CHARS = frozenset("0123456789abcdefABCDEF:.*[]")
_HOST_SCAN_WINDOW = 64


def parse_listen_endpoints(listing: str) -> set[tuple[str, int]]:
    """Parse ``ss``/``netstat``/``lsof`` listener text into (host, port) pairs."""
    out: set[tuple[str, int]] = set()
    for line in str(listing or "").splitlines():
        if "listen" not in line.lower():
            continue
        pos = 0
        length = len(line)
        while pos < length:
            colon = line.find(":", pos)
            if colon < 0:
                break
            end = colon + 1
            while end < length and end - colon <= 5 and line[end].isdigit():
                end += 1
            if end == colon + 1 or (end < length and line[end].isalnum()):
                pos = colon + 1
                continue
            port = int(line[colon + 1 : end])
            if not 0 < port < 65536:
                pos = colon + 1
                continue
            host_start = colon
            floor = max(0, colon - _HOST_SCAN_WINDOW)
            while host_start > floor and line[host_start - 1] in _HOST_CHARS:
                host_start -= 1
            host = line[host_start:colon].strip("[]")
            if host:
                out.add((host, port))
            pos = end
    return out


def _proc_listen_endpoints() -> set[tuple[str, int]]:
    """Read TCP listeners from /proc/net/tcp{,6} without spawning tools."""
    out: set[tuple[str, int]] = set()
    for name, family in (("tcp", 4), ("tcp6", 6)):
        path = Path("/proc/net") / name
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            columns = line.split()
            if len(columns) < 4 or columns[3] != "0A":
                continue
            try:
                ip_hex, port_hex = columns[1].split(":")
                port = int(port_hex, 16)
                if family == 4:
                    host = str(ipaddress.IPv4Address(struct.pack("<L", int(ip_hex, 16))))
                else:
                    raw = bytes.fromhex(ip_hex)
                    host = str(ipaddress.IPv6Address(b"".join(raw[i : i + 4][::-1] for i in range(0, 16, 4))))
            except (ValueError, struct.error):
                continue
            out.add((host, port))
    return out


def expected_ports() -> list[int]:
    """Return default/configured loop ports worth checking on a host."""
    ports: list[int] = []
    try:
        from core.config import load_payload

        payload = load_payload() or {}
        for key in ("c2_port", "lport", "http_port", "browser_sync_port", "lazy_proxy_port"):
            raw = payload.get(key)
            if raw not in (None, ""):
                try:
                    value = int(raw)
                except (TypeError, ValueError):
                    continue
                if 1 <= value <= 65535 and value not in ports:
                    ports.append(value)
    except Exception:
        pass
    return ports or [8787, 5000]


def check_ports(endpoints: set[tuple[str, int]], ports: list[int] | None = None) -> list[dict[str, Any]]:
    """Flag configured loop ports found listening."""
    wanted = set(ports or expected_ports())
    findings: list[dict[str, Any]] = []
    for host, port in sorted(endpoints):
        if port in wanted:
            findings.append(
                _finding(
                    "ports",
                    "medium",
                    f"loop port listening: {host}:{port}",
                    f"configured loop service port {port} is listening on {host}",
                    "Ports are configurable; a hit is a lead, not attribution.",
                    f"{host}:{port}",
                )
            )
    return findings


def _triage_roots() -> list[Path]:
    """Return the directories host triage may inspect."""
    roots: list[Path] = []
    configured = str(os.environ.get("LAZYOWN_HOST_TRIAGE_ROOTS", "") or "").strip()
    for item in configured.split(os.pathsep):
        if item.strip():
            roots.append(Path(item.strip()))
    for default in (Path.cwd(), Path.home(), Path(tempfile.gettempdir())):
        if default not in roots:
            roots.append(default)
    return roots


def _confined_triage_path(raw: Path | str) -> Path:
    """Resolve one triage path only when it stays under an allowed root."""
    text = str(raw or "").strip()
    if not text or "\x00" in text or any(ord(char) < 0x20 or ord(char) == 0x7F for char in text):
        raise ValueError("invalid triage path")
    for root in _triage_roots():
        try:
            return Path(realpath_within_base(str(root), text))
        except SecurityViolation:
            continue
    raise ValueError("triage path escapes the allowed roots")


def check_artifacts(sessions_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Flag LazyOwn state/artefact files present under the sessions tree."""
    base = _confined_triage_path(sessions_dir if sessions_dir else "sessions")
    findings: list[dict[str, Any]] = []
    if not base.is_dir():
        return findings
    for relative, title, severity in HOST_ARTIFACTS:
        try:
            candidate = Path(realpath_within_base(str(base), relative))
        except SecurityViolation:
            continue
        if candidate.exists():
            findings.append(
                _finding(
                    "artifacts",
                    severity,
                    title,
                    f"{relative} exists under {base}",
                    "Artifacts can be copied, renamed or deleted; verify provenance and timestamps.",
                    str(candidate),
                )
            )
    try:
        db_path = Path(realpath_within_base(str(base), "db/loop_state.db"))
    except SecurityViolation:
        db_path = None
    if db_path is not None and db_path.is_file():
        findings.append(
            _finding(
                "artifacts",
                "high",
                "loop security/state SQLite database",
                f"{db_path} exists (tables: {', '.join(_SCHEMA_TABLES)})",
                "Database filename is predictable but may be moved; inspect schema rows directly.",
                str(db_path),
            )
        )
    return findings


def _read_marker_text(path: Path) -> str:
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as handle:
                return handle.read(4_000_000)
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return handle.read(4_000_000)
    except (OSError, EOFError, UnicodeError):
        return ""


def check_logs(paths: list[Path] | list[str]) -> list[dict[str, Any]]:
    """Scan supplied log files for LazyOwn activity markers."""
    findings: list[dict[str, Any]] = []
    for raw in paths or []:
        try:
            path = _confined_triage_path(raw)
        except (PermissionError, ValueError):
            continue
        if not path.is_file():
            continue
        text = _read_marker_text(path)
        if not text:
            continue
        for marker, title, severity in LOG_MARKERS:
            if marker in text:
                findings.append(
                    _finding(
                        "logs",
                        severity,
                        title,
                        f"marker {marker!r} found in {path}",
                        "Logs that quote docs/tests also match this string; corroborate with host state.",
                        str(path),
                    )
                )
    return findings


def _env_has_proxy_ca(env: dict[str, str]) -> tuple[bool, bool, list[str]]:
    proxy_vars = [name for name in PROXY_ENV_VARS if str(env.get(name) or "").strip()]
    ca_vars = [
        name
        for name in CA_ENV_VARS
        if str(env.get(name) or "").strip()
        and any(base in str(env.get(name)) for base in CA_BASENAMES)
    ]
    return bool(proxy_vars), bool(ca_vars), proxy_vars + ca_vars


def check_process_env(proc_dump: str = "", scan_proc: bool = True) -> list[dict[str, Any]]:
    """Detect proxy + CA-trust injection in a process-environment dump or /proc."""
    findings: list[dict[str, Any]] = []
    blocks: list[tuple[str, dict[str, str]]] = []
    if proc_dump:
        current = ""
        env: dict[str, str] = {}
        for line in proc_dump.splitlines():
            if line.startswith("# "):
                if current and env:
                    blocks.append((current, env))
                current = line[2:].strip()
                env = {}
                continue
            if "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
        if current and env:
            blocks.append((current, env))
    elif scan_proc:
        proc = Path("/proc")
        if proc.is_dir():
            for entry in sorted(proc.iterdir(), key=lambda item: item.name):
                if not entry.name.isdigit():
                    continue
                try:
                    raw = (entry / "environ").read_bytes()
                except OSError:
                    continue
                env = {}
                for item in raw.split(b"\0"):
                    if b"=" in item:
                        key, value = item.split(b"=", 1)
                        env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
                if env:
                    blocks.append((f"pid {entry.name}", env))
    for label, env in blocks:
        has_proxy, has_ca, names = _env_has_proxy_ca(env)
        if has_ca and has_proxy:
            findings.append(
                _finding(
                    "process_env",
                    "high",
                    "process carries proxy plus recording-proxy CA trust",
                    f"{label}: {', '.join(names)}",
                    "Corporate proxies with no interceptor CA are intentionally not flagged.",
                    label,
                )
            )
        elif has_ca:
            findings.append(
                _finding(
                    "process_env",
                    "medium",
                    "process trusts an interceptor CA file",
                    f"{label}: {', '.join(names)}",
                    "A standalone interceptor CA is a triage lead, not proof of LazyOwn.",
                    label,
                )
            )
    return findings


def run_triage(
    *,
    sessions_dir: Path | str | None = None,
    ports_from: str = "",
    log_paths: list[str] | None = None,
    proc_from: str = "",
    scan_proc: bool = True,
    ports: list[int] | None = None,
) -> dict[str, Any]:
    """Run every read-only triage check and return findings with limitations."""
    limitations = [
        "Static markers can be renamed or removed; absence of findings is not proof the host is clean.",
        "Port, path and env checks only inspect local state and make no network connection.",
    ]
    endpoints = parse_listen_endpoints(ports_from) if ports_from else _proc_listen_endpoints()
    if not endpoints:
        limitations.append("No listening sockets were readable; pass ports_from or run on a host exposing /proc/net/tcp.")
    findings: list[dict[str, Any]] = []
    findings.extend(check_ports(endpoints, ports))
    findings.extend(check_artifacts(sessions_dir))
    findings.extend(check_logs(list(log_paths or [])))
    findings.extend(check_process_env(proc_from, scan_proc=scan_proc and not proc_from))
    return {
        "findings": findings,
        "count": len(findings),
        "checks": ["ports", "artifacts", "logs", "process_env"],
        "limitations": limitations,
        "severity_counts": {
            level: sum(1 for item in findings if item["severity"] == level)
            for level in ("low", "medium", "high", "critical")
        },
        "tool_path": shutil.which("ss") or "",
    }


__all__ = [
    "CA_ENV_VARS",
    "HOST_ARTIFACTS",
    "LOG_MARKERS",
    "PROXY_ENV_VARS",
    "check_artifacts",
    "check_logs",
    "check_ports",
    "check_process_env",
    "expected_ports",
    "parse_listen_endpoints",
    "run_triage",
]
