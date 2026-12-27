"""Bounded credential validation against already-discovered target services.

Untrusted credential files are never trusted just because they parse; each
pair is tested once against the open services from the scan. Probes use
non-interactive tools with secrets kept out of argv and logs (SSHPASS env,
owner-only auth files), fail soft when a tool is missing, and never raise.
"""

from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

MAX_CREDENTIALS = 8
DEFAULT_TIMEOUT_SEC = 6.0
_OK_MARKER = "LZ_CRED_PROBE_OK"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_SERVICE_NAMES = {
    "ssh": "ssh",
    "openssh": "ssh",
    "smb": "smb",
    "microsoft-ds": "smb",
    "netbios-ssn": "smb",
    "smb2": "smb",
    "winrm": "winrm",
    "wsman": "winrm",
    "ftp": "ftp",
}
_PORTS = {22: "ssh", 139: "smb", 445: "smb", 5985: "winrm", 5986: "winrm", 21: "ftp"}
_PRIORITY = {"ssh": 0, "smb": 1, "winrm": 2, "ftp": 3}
_LOCKOUT_RE = re.compile(
    r"account[^\n]*(?:locked|lockout)|locked out|too many (?:authentication|failed|login) attempts|"
    r"nt_status_account_locked_out|status_account_locked_out|kicked out",
    re.IGNORECASE,
)
_ATTEMPT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS credential_probe_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    target TEXT NOT NULL,
    username TEXT NOT NULL,
    service TEXT NOT NULL DEFAULT '',
    port INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_cred_probe_account
    ON credential_probe_attempts(target, username, ts);
CREATE TABLE IF NOT EXISTS credential_probe_lockouts (
    target TEXT NOT NULL,
    username TEXT NOT NULL,
    ts REAL NOT NULL,
    service TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (target, username)
);
"""
_ATTEMPT_SCHEMA_TOKEN = "credential_probe_attempts"


def _probe_config() -> dict[str, Any]:
    """Return merged credential probe pacing configuration."""
    try:
        from modules import orchestrator_config

        return dict(orchestrator_config.credential_probe_config() or {})
    except Exception:
        return {
            "enabled": True,
            "window_sec": 900.0,
            "max_attempts_per_account": 1,
            "lockout_threshold": 0,
            "strict_host_key": True,
            "min_delay_sec": 0.0,
            "jitter_sec": 0.0,
        }


def _attempts_conn():
    """Return the shared loop database with the probe-attempt schema."""
    from modules.loop import state_db

    return state_db.ensure_schema(_ATTEMPT_SCHEMA_SQL, _ATTEMPT_SCHEMA_TOKEN)


def _is_account_locked(conn, target: str, username: str) -> bool:
    """Return True when a lockout was already observed for target/account."""
    row = conn.execute(
        "SELECT 1 FROM credential_probe_lockouts WHERE target = ? AND username = ?",
        (target, username),
    ).fetchone()
    return row is not None


def _note_account_lockout(target: str, username: str, service: str, now: float | None = None) -> bool:
    """Persist a lockout observation so no later pair retries that account."""
    stamp = time.time() if now is None else float(now)
    try:
        conn = _attempts_conn()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT OR REPLACE INTO credential_probe_lockouts(target, username, ts, service) VALUES (?, ?, ?, ?)",
            (target, username, stamp, service),
        )
        conn.commit()
        return True
    except Exception:
        return False


def _signal_spray_lockout(target: str) -> None:
    """Report an observed lockout to the shared spray limiter (fail-soft)."""
    try:
        from modules import lazy_runner

        limiter = lazy_runner._spray_limiter()
        limiter.note_lockout(limiter.key_for("", target))
    except Exception:
        return


def _reserve_attempt(target: str, username: str, service: str, port: int, now: float, config: Mapping[str, Any]) -> bool:
    """Reserve one account authentication attempt when pacing allows it."""
    if not bool(config.get("enabled", True)):
        return True
    window = max(1.0, float(config.get("window_sec", 900.0) or 900.0))
    max_attempts = max(0, int(config.get("max_attempts_per_account", 1) or 0))
    threshold = max(0, int(config.get("lockout_threshold", 0) or 0))
    allowed = max_attempts if threshold <= 0 else min(max_attempts, max(0, threshold - 1))
    try:
        conn = _attempts_conn()
        if _is_account_locked(conn, target, username):
            return False
        conn.execute("BEGIN IMMEDIATE")
        cutoff = now - window
        conn.execute(
            "DELETE FROM credential_probe_attempts WHERE target = ? AND username = ? AND ts < ?",
            (target, username, now - max(window * 24.0, 86400.0)),
        )
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM credential_probe_attempts"
            " WHERE target = ? AND username = ? AND ts >= ?",
            (target, username, cutoff),
        ).fetchone()["n"]
        if int(count or 0) >= allowed:
            conn.commit()
            return False
        conn.execute(
            "INSERT INTO credential_probe_attempts(ts, target, username, service, port) VALUES (?, ?, ?, ?, ?)",
            (now, target, username, service, int(port)),
        )
        conn.commit()
        return True
    except Exception:
        return False


@dataclass(frozen=True)
class CredentialValidation:
    """Outcome for one credential pair tested against the target.

    Attributes:
        username: Account name tested.
        password: Secret tested; excluded from ``repr`` and never logged.
        ok: True when one service accepted the pair.
        service: Service protocol that accepted it.
        port: Service port used for the probe.
        detail: Short non-secret diagnostic.
    """

    username: str
    password: str = field(default="", repr=False)
    ok: bool = False
    service: str = ""
    port: int = 0
    detail: str = ""


def _clean_value(value: Any) -> str:
    """Return a stripped value or empty when it carries control characters."""
    text = str(value or "").strip()
    if not text or any(ch in text for ch in ("\x00", "\n", "\r")):
        return ""
    return text


def _port_int(value: Any) -> int:
    """Return a valid TCP port or zero."""
    try:
        port = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return port if 0 < port < 65536 else 0


def normalize_services(services: Iterable[Any] | None) -> list[tuple[str, int]]:
    """Map discovered services to supported probe protocols and ports.

    Args:
        services: Rows with ``port`` and ``name``/``service`` or ``(port, name)``.

    Returns:
        Deduplicated ``(protocol, port)`` pairs ordered by probe priority.
    """
    found: dict[tuple[str, int], None] = {}
    for row in services or ():
        port = 0
        name = ""
        if isinstance(row, Mapping):
            port = _port_int(row.get("port"))
            name = str(row.get("name", "") or row.get("service", "") or "").strip().lower()
        elif isinstance(row, (tuple, list)) and row:
            if len(row) >= 2 and _port_int(row[0]):
                port = _port_int(row[0])
                name = str(row[1] or "").strip().lower()
            else:
                name = str(row[0] or "").strip().lower()
        elif isinstance(row, str):
            body = row.strip().lower()
            if "/" in body:
                left, _, right = body.partition("/")
                port = _port_int(right) or _port_int(left)
                name = left if _port_int(left) == 0 else body.partition("/")[2]
            else:
                name = body
        protocol = _PORTS.get(port, "")
        for token, canonical in _SERVICE_NAMES.items():
            if not protocol and token in name:
                protocol = canonical
                break
        if not protocol:
            continue
        if not port:
            port = next((p for p, proto in _PORTS.items() if proto == protocol), 0)
        if port:
            found[(protocol, port)] = None
    return sorted(found, key=lambda item: (_PRIORITY.get(item[0], 9), item[1]))


def _private_file(prefix: str, content: str) -> str:
    """Create an owner-only temporary file and return its path."""
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".cfg")
    try:
        os.chmod(path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _probe_ssh(target: str, username: str, password: str, port: int, timeout: float) -> tuple[bool, str]:
    """Validate one SSH password using SSHPASS via ``sshpass -e``."""
    if not shutil.which("sshpass") or not shutil.which("ssh"):
        return False, "sshpass/ssh unavailable"
    strict = bool(_probe_config().get("strict_host_key", True))
    host_key_args = (
        ["-o", "StrictHostKeyChecking=yes"]
        if strict
        else ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]
    )
    argv = [
        "sshpass",
        "-e",
        "ssh",
        "-o",
        "BatchMode=no",
        *host_key_args,
        "-o",
        f"ConnectTimeout={max(2, int(timeout))}",
        "-o",
        "NumberOfPasswordPrompts=1",
        "-o",
        "PubkeyAuthentication=no",
        "-o",
        "PreferredAuthentications=password",
        "-p",
        str(port),
        f"{username}@{target}",
        f"echo {_OK_MARKER}",
    ]
    from core.safe_exec import safe_run_argv

    result = safe_run_argv(argv, timeout=timeout + 2.0, extra_env={"SSHPASS": password})
    output = f"{result.stdout or ''}\n{result.stderr or ''}"
    if result.returncode == 0 and _OK_MARKER in output:
        return True, "ssh login accepted"
    if _LOCKOUT_RE.search(output):
        return False, "ssh account locked"
    if "permission denied" in output.lower():
        return False, "ssh authentication rejected"
    return False, "ssh probe failed"


def _probe_smb(target: str, username: str, password: str, port: int, timeout: float) -> tuple[bool, str]:
    """Validate one SMB credential with an owner-only smbclient auth file."""
    if not shutil.which("smbclient"):
        return False, "smbclient unavailable"
    auth_path = ""
    try:
        auth_path = _private_file("lz_smb_", f"username = {username}\npassword = {password}\n")
        from core.safe_exec import safe_run_argv

        argv = ["smbclient", f"//{target}/IPC$", "-p", str(port), "-A", auth_path, "-c", "exit"]
        result = safe_run_argv(argv, timeout=timeout + 2.0)
        output = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
        if result.returncode == 0 and "nt_status_logon_failure" not in output:
            return True, "smb login accepted"
        if _LOCKOUT_RE.search(output):
            return False, "smb account locked"
        if "nt_status_logon_failure" in output or "nt_status_access_denied" in output:
            return False, "smb authentication rejected"
        return False, "smb probe failed"
    finally:
        if auth_path:
            try:
                os.unlink(auth_path)
            except OSError:
                pass


def _probe_winrm(target: str, username: str, password: str, port: int, timeout: float) -> tuple[bool, str]:
    """Validate one WinRM credential through netexec with a password file."""
    binary = next(
        (path for name in ("nxc", "netexec", "crackmapexec") if (path := shutil.which(name))),
        "",
    )
    if not binary:
        return False, "netexec/nxc unavailable"
    password_path = ""
    try:
        password_path = _private_file("lz_winrm_", password)
        from core.safe_exec import safe_run_argv

        argv = [
            binary,
            "winrm",
            target,
            "-u",
            username,
            "-p",
            password_path,
            "--port",
            str(port),
            "--http-timeout",
            str(max(1, int(timeout))),
            "--no-progress",
        ]
        result = safe_run_argv(argv, timeout=timeout + 3.0)
        output = _ANSI_RE.sub("", f"{result.stdout or ''}\n{result.stderr or ''}").lower()
        if _LOCKOUT_RE.search(output):
            return False, "winrm account locked"
        if "status_logon_failure" in output or "invalid" in output and "credential" in output:
            return False, "winrm authentication rejected"
        if "executed command" in output or "pwn3d" in output or re.search(r"winrm\s+\S+\s+\d+\s+\S+\s+\[\+\]", output):
            return True, "winrm login accepted"
        return False, "winrm authentication rejected"
    finally:
        if password_path:
            try:
                os.unlink(password_path)
            except OSError:
                pass


def _probe_ftp(target: str, username: str, password: str, port: int, timeout: float) -> tuple[bool, str]:
    """Validate one FTP credential through curl with an owner-only netrc file."""
    if not shutil.which("curl"):
        return False, "curl unavailable"
    netrc_path = ""
    try:
        content = f"machine {target}\nlogin {username}\npassword {password}\n"
        netrc_path = _private_file("lz_ftp_", content)
        from core.safe_exec import safe_run_argv

        argv = [
            "curl",
            "--silent",
            "--show-error",
            "--fail",
            "--max-time",
            str(max(1, int(timeout))),
            "--netrc-file",
            netrc_path,
            "--list-only",
            f"ftp://{target}:{port}/",
        ]
        result = safe_run_argv(argv, timeout=timeout + 2.0)
        if result.returncode == 0:
            return True, "ftp login accepted"
        return False, "ftp authentication rejected"
    finally:
        if netrc_path:
            try:
                os.unlink(netrc_path)
            except OSError:
                pass


_PROBES = {"ssh": _probe_ssh, "smb": _probe_smb, "winrm": _probe_winrm, "ftp": _probe_ftp}


def validate_credentials(
    target: str,
    credentials: Iterable[tuple[str, str] | Mapping[str, Any]],
    services: Iterable[Any] | None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    limit: int = MAX_CREDENTIALS,
    now: float | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    rng: Callable[[float, float], float] | None = None,
) -> list[CredentialValidation]:
    """Test each credential pair once against discovered supported services.

    Args:
        target: Target host in scope.
        credentials: Pairs or mappings with ``username``/``password``.
        services: Discovered services (port/name mappings or pairs).
        timeout: Per-probe timeout in seconds.
        limit: Maximum pairs tested, clamped to 1..MAX_CREDENTIALS.
        now: Injectable epoch seconds for deterministic tests.
        sleep_fn: Injectable sleep function for probe jitter tests.
        rng: Injectable uniform sampler for probe jitter tests.

    Returns:
        One result per tested pair, in input order. Secrets are not logged.
    """
    host = str(target or "").strip()
    normalized_services = normalize_services(services)
    pairs: list[tuple[str, str]] = []
    for item in credentials or ():
        if isinstance(item, Mapping):
            user = _clean_value(item.get("username"))
            secret = _clean_value(item.get("password"))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            user, secret = _clean_value(item[0]), _clean_value(item[1])
        else:
            continue
        if user and secret and (user, secret) not in pairs:
            pairs.append((user, secret))
    pairs = pairs[: max(1, min(MAX_CREDENTIALS, int(limit or MAX_CREDENTIALS)))]
    if not host or not pairs:
        return []
    if not normalized_services:
        return [
            CredentialValidation(user, secret, False, detail="no supported open service to test")
            for user, secret in pairs
        ]
    results: list[CredentialValidation] = []
    config = _probe_config()
    moment = time.time() if now is None else float(now)
    sleep = sleep_fn or time.sleep
    sampler = rng or random.uniform
    base_delay = max(0.0, float(config.get("min_delay_sec", 0.0) or 0.0))
    jitter = max(0.0, float(config.get("jitter_sec", 0.0) or 0.0))

    def _pace(attempt_index: int) -> None:
        if attempt_index <= 0:
            return
        delay = base_delay + (sampler(0.0, jitter) if jitter > 0 else 0.0)
        if delay > 0:
            sleep(delay)

    attempt_index = 0
    for user, secret in pairs:
        last_detail = "no service accepted the credential"
        matched = False
        for protocol, port in normalized_services:
            if not _reserve_attempt(host, user, protocol, port, moment, config):
                last_detail = f"{protocol}: account attempt pacing exhausted"
                break
            _pace(attempt_index)
            attempt_index += 1
            probe = _PROBES[protocol]
            try:
                ok, detail = probe(host, user, secret, port, max(1.0, float(timeout)))
            except (subprocess.TimeoutExpired, TimeoutError):
                ok, detail = False, f"{protocol} probe timed out"
            except Exception as exc:
                ok, detail = False, f"{protocol} probe error: {type(exc).__name__}"
            if ok:
                results.append(CredentialValidation(user, secret, True, protocol, port, detail))
                matched = True
                break
            if _LOCKOUT_RE.search(str(detail or "")):
                _note_account_lockout(host, user, protocol, moment)
                _signal_spray_lockout(host)
                last_detail = f"{protocol}: {detail}"
                break
            last_detail = f"{protocol}: {detail}"
        if not matched:
            results.append(CredentialValidation(user, secret, False, detail=last_detail))
    return results


__all__ = [
    "CredentialValidation",
    "DEFAULT_TIMEOUT_SEC",
    "MAX_CREDENTIALS",
    "normalize_services",
    "validate_credentials",
]
