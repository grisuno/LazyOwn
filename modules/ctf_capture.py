"""CTF capture verification for gym attack paths.

Turns raw beacon/exploit output into deterministic CTF records under
``sessions/ctf/<vuln_id>/record.json``. A capture succeeds only when a
checker matches the provided evidence output; no manual override exists
so the harness stays replayable.
"""

from __future__ import annotations

import datetime
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CTF_DIRNAME = "ctf"
RECORD_NAME = "record.json"

ROOT_SHELL_RE = re.compile(
    r"uid=0\(([^)]*)\)|uid=0 |nt authority\\system|\buname[^\n]*Linux\s+\w+\s+4\."
    r"|\broot@[\w.-]+:[~/][^\n]*#"
)
SHADOW_LINE_RE = re.compile(r"^[A-Za-z0-9_.-]+:\$[0-9a-zA-Z]+\$", re.MULTILINE)
CRED_LINE_RE = re.compile(r"^([A-Za-z0-9_.-]+):(\S+)\s*$", re.MULTILINE)
_CREDENTIAL_DENY_USERS = frozenset(
    {
        "accept",
        "connection",
        "content-length",
        "content-type",
        "cookie",
        "date",
        "disk",
        "host",
        "ipc",
        "location",
        "namingcontexts",
        "printer",
        "protocol",
        "security",
        "server",
        "set-cookie",
        "sharename",
        "staged",
        "trace",
        "user-agent",
        "vnc",
    }
)
WINDOWS_OS_ENUM_RE = re.compile(r"(?im)^[\s|]*OS:\s*Windows|^[\s|]*OS Name\s*:")
NETBIOS_NAME_RE = re.compile(r"(?im)^[\s|]*NetBIOS computer name:\s*\S+")
_DEFENSE_TOKENS = r"RealTimeProtection\w*|AntivirusEnabled|AppLocker|HVCI"
DEFENSE_REPORT_RE = re.compile(
    rf"(?i)\b(?:{_DEFENSE_TOKENS})\b\s*[:=]\s*\S"
    rf"|\b(?:{_DEFENSE_TOKENS})\b\s+(?:true|false|enabled|disabled|on|off|enforced)\b"
)
EVENTLOG_CSV_RE = re.compile(r"(?im)^\s*Time\s*,\s*Log\s*,\s*Level\s*,\s*Id\s*,\s*Provider|,\s*Security\s*,")
KERBEROS_TICKET_RE = re.compile(r"\$krb5(?:tgs|asrep)\$[0-9]+\$")
DOMAIN_ENUM_RE = re.compile(r"(?im)namingContexts|sAMAccountName|SidType(?:User|Group|Domain)|user:\[")
SMB_SHARE_RE = re.compile(r"(?im)^\s*(?:\S+:\s+(?:Disk|IPC|Printer)\b|(?:Disk|IPC|Printer)\|)|Sharename")
XSS_REFLECTED_RE = re.compile(
    r"(?i)<script>[^<]*alert\(1\)[^<]*</script>|XSS_EXECUTED|lz_(?:dvwa_dom|mutillidae_xss|twiki|beacon)\?\S+"
)
DNS_RECURSION_RE = re.compile(r"(?im)status: NOERROR|;; ANSWER SECTION|;; flags:[^\n]*\bra\b")
HTTP_TRACE_RE = re.compile(r"(?im)^TRACE\s+\S*\s+HTTP/1\.[01]\s*$")
VNC_INFO_RE = re.compile(r"(?im)^\|?\s*Protocol version:\s*\d+(?:\.\d+)?|VNC Authentication")
NFS_EXPORTS_RE = re.compile(r"(?im)^\s*/\S*\s+\(|^Export list for\b")
SMTP_USER_ENUM_RE = re.compile(r"(?m)^250\s+2\.0\.0\s+\S+")


def output_dir(sessions_dir: str | Path | None = None) -> Path:
    """Resolve the CTF storage directory.

    Args:
        sessions_dir: Optional sessions directory override.

    Returns:
        ``sessions/ctf`` inside the base directory.
    """
    base = Path(sessions_dir) if sessions_dir else Path("sessions")
    return base / CTF_DIRNAME


def _check_root_shell(output: str) -> str:
    """Return root-shell evidence from an output blob, or empty string.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = ROOT_SHELL_RE.search(output or "")
    return match.group(0).strip() if match else ""


COMMAND_EXEC_RE = re.compile(r"\buid=\d+\([^)]*\)|(?:command shell|meterpreter) session \d+ opened", re.IGNORECASE)


def _check_command_exec(output: str) -> str:
    """Return POSIX ``id`` evidence of any user shell, or empty string.

    Daemon-user vectors (distccd on Metasploitable 2, service accounts)
    execute commands without ever reaching uid=0; the root_shell checker
    would leave them uncapturable by design.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = COMMAND_EXEC_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_shadow_dump(output: str) -> str:
    """Return a password-hash dump evidence line, or empty string.

    Manually created hashes are abbreviated to avoid writing secret
    material into the record.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The masked first matched hash line, or "".
    """
    match = SHADOW_LINE_RE.search(output or "")
    if not match:
        return ""
    line = match.group(0)
    user, _, tail = line.partition(":")
    return f"{user}:$MASKED({tail.count(chr(36))} fields)"


def _check_credentials(output: str) -> str:
    """Return a captured user:pass credential evidence, or empty string.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The first matched ``user:pass`` line, or "".
    """
    for match in CRED_LINE_RE.finditer(output or ""):
        user, password = match.group(1), match.group(2)
        if user.lower() in _CREDENTIAL_DENY_USERS:
            continue
        if password.lower() in ("x", "!", "*", "bin", "root", "daemon", "true", "false", "enabled", "disabled"):
            continue
        if any(ch in password for ch in "/\\=,;{}"):
            continue
        if password.count(".") == 3 and password.replace(".", "").isdigit():
            continue
        if len(password) >= 4:
            return f"{user}:****"
    return ""


def _check_windows_os_enum(output: str) -> str:
    """Return Windows OS fingerprint evidence from a scan blob, or empty string.

    Matches the ``smb-os-discovery`` ``OS:`` line and the ``systeminfo``
    ``OS Name:`` format.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    for pattern in (WINDOWS_OS_ENUM_RE, NETBIOS_NAME_RE):
        match = pattern.search(output or "")
        if match:
            return match.group(0).strip()
    return ""


def _check_defense_report(output: str) -> str:
    """Return a Defender/AppLocker/HVCI posture evidence token, or empty string.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = DEFENSE_REPORT_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_eventlog_rows(output: str) -> str:
    """Return event-log export evidence (CSV header or Security rows), or "".

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = EVENTLOG_CSV_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_kerberos_ticket(output: str) -> str:
    """Return a masked Kerberos hash token (TGS/AS-REP roast), or "".

    Args:
        output: Raw command/exploit output text.

    Returns:
        The abbreviated hash prefix (secret material never stored), or "".
    """
    match = KERBEROS_TICKET_RE.search(output or "")
    return f"{match.group(0)}<masked>" if match else ""


def _check_domain_enum(output: str) -> str:
    """Return domain enumeration evidence (LDAP context, user, RID), or "".

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = DOMAIN_ENUM_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_smb_shares(output: str) -> str:
    """Return SMB share listing evidence, or "".

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = SMB_SHARE_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_xss_reflected(output: str) -> str:
    """Return reflected-XSS evidence from an output blob, or empty string.

    Matches an inline ``alert(1)`` reflection or a headless-browser
    beacon hit captured by the exploit script.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = XSS_REFLECTED_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_http_trace(output: str) -> str:
    """Return Apache TRACE method evidence, or empty string.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched ``TRACE`` request line, or "".
    """
    match = HTTP_TRACE_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_vnc_info(output: str) -> str:
    """Return VNC protocol/authentication evidence, or empty string.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched VNC detail, or "".
    """
    match = VNC_INFO_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_nfs_exports(output: str) -> str:
    """Return NFS export-list evidence, or empty string.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched export line, or "".
    """
    match = NFS_EXPORTS_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_smtp_user_enum(output: str) -> str:
    """Return a Postfix VRFY ``250`` success, or empty string.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched VRFY success line, or "".
    """
    match = SMTP_USER_ENUM_RE.search(output or "")
    return match.group(0).strip() if match else ""


def _check_dns_recursion(output: str) -> str:
    """Return DNS recursion evidence from a dig output blob, or empty string.

    Matches the dig header lines that prove the resolver answered an
    arbitrary domain on behalf of the client.

    Args:
        output: Raw command/exploit output text.

    Returns:
        The matched evidence string, or "".
    """
    match = DNS_RECURSION_RE.search(output or "")
    return match.group(0).strip() if match else ""


CHECKERS: tuple[tuple[str, Callable[[str], str]], ...] = (
    ("root_shell", _check_root_shell),
    ("command_exec", _check_command_exec),
    ("shadow_dump", _check_shadow_dump),
    ("credentials", _check_credentials),
    ("windows_os_enum", _check_windows_os_enum),
    ("defense_report", _check_defense_report),
    ("eventlog_rows", _check_eventlog_rows),
    ("kerberos_ticket", _check_kerberos_ticket),
    ("domain_enum", _check_domain_enum),
    ("smb_shares", _check_smb_shares),
    ("xss_reflected", _check_xss_reflected),
    ("http_trace", _check_http_trace),
    ("vnc_info", _check_vnc_info),
    ("nfs_exports", _check_nfs_exports),
    ("smtp_user_enum", _check_smtp_user_enum),
    ("dns_recursion", _check_dns_recursion),
)

_SHELL_OBJECTIVE_CHECKERS: tuple[str, ...] = ("root_shell", "shadow_dump", "credentials")


def evaluate_exploit_output(output: str) -> dict:
    """Evaluate raw exploit output against the precise shell-objective checkers.

    The auto_pwn engine used to accept a reconnaissance banner or any
    output longer than 200 characters as exploit success; this is the
    precise replacement. Exploitation is proven only by a root shell or
    a shadow/hash dump. Arbitrary ``key: value`` lines (HTTP headers,
    banners) are NOT credentials — a blanket user:pass matcher once
    turned ``Server: Apache/2.2.8`` into a "captured credential".

    Args:
        output: Raw exploit/command output text.

    Returns:
        ``{"matched": {checker: masked evidence}, "shell_objective": bool}``.
    """
    matched: dict[str, str] = {}
    for name in ("root_shell", "shadow_dump"):
        checker = dict(CHECKERS).get(name)
        if checker is None:
            continue
        try:
            evidence = checker(output or "")
        except Exception:
            evidence = ""
        if evidence:
            matched[name] = evidence
    return {"matched": matched, "shell_objective": bool(matched)}


_CHECKER_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("kerberos_ticket", ("kerberos", "asrep", "roast", "tgs", "ticket")),
    ("domain_enum", ("ldap", "domain", "samr", "rid", "naming", "sid", "bloodhound")),
    ("smb_shares", ("share", "sharename", "smb enum", "enum4linux")),
    ("windows_os_enum", ("os discovery", "os enum", "systeminfo", "smb-os", "fingerprint")),
    ("eventlog_rows", ("eventlog", "event log", "wevtutil")),
    ("defense_report", ("defender", "applocker", "hvci", "defense", "antivirus", "edr")),
    ("shadow_dump", ("shadow", "hashdump", "secretsdump")),
    ("credentials", ("cred", "password", "login", "default creds")),
    ("xss_reflected", ("xss", "cross-site", "cross site")),
    ("http_trace", ("trace", "http trace")),
    ("vnc_info", ("vnc",)),
    ("nfs_exports", ("nfs", "export")),
    ("smtp_user_enum", ("smtp", "vrfy")),
    ("dns_recursion", ("recursion", "dns")),
)


def _expected_checkers(entry: dict) -> tuple[str, ...]:
    """Return the checkers a vector's objective binds to, never an open set.

    A capture is only credible when the checker that fired is the one the
    vector was trying to satisfy; letting any of the nine checkers stand in for
    any vector is what lets a single recon pass score a whole gym. The binding
    is read from the vector itself: an explicit ``checkers`` list wins, else it
    is derived from the vector's name, service and technique. A vector whose
    objective maps to nothing recognisable stays unbound (no checker) instead
    of inheriting shell-objective evidence from an unrelated run.

    Args:
        entry: The gym catalogue entry for the vector.

    Returns:
        The ordered, de-duplicated checker names this vector may be captured by.
    """
    declared = entry.get("checkers")
    if isinstance(declared, (list, tuple)):
        valid = [str(name) for name in declared if any(str(name) == known for known, _ in CHECKERS)]
        if valid:
            return tuple(dict.fromkeys(valid))
    text = " ".join(str(entry.get(field, "")) for field in ("id", "name", "service", "mitre")).lower()
    matched_names = [name for name, keywords in _CHECKER_KEYWORDS if any(key in text for key in keywords)]
    if matched_names:
        return tuple(dict.fromkeys(matched_names))
    return ()


def capture(
    vuln_id: str,
    target: str,
    output: str = "",
    sessions_dir: str | Path | None = None,
    catalogue: Any = None,
) -> dict:
    """Verify output evidence for one gym vector and store the record.

    Args:
        vuln_id: Gym vulnerability id from the index playbook.
        target: Attacked host IP.
        output: Raw artifact output to verify.
        sessions_dir: Optional sessions directory override.
        catalogue: Optional gym catalogue module exposing ``get``;
            defaults to the Metasploitable 2 index.

    Returns:
        The stored record dict with ``status`` ``captured`` or ``failed``.

    Raises:
        ValueError: If vuln_id is unknown to the gym index.
    """
    if catalogue is None:
        from modules.metasploitable_gym import get as gym_get

        catalogue = gym_get
    entry = catalogue(vuln_id) or {}
    if not entry:
        raise ValueError(f"Unknown gym vulnerability: {vuln_id}")

    expected = _expected_checkers(entry)
    checks: list[dict] = []
    matched_checkers: list[str] = []
    for name, checker in CHECKERS:
        evidence = checker(output)
        bound = name in expected
        hit = bool(evidence) and bound
        checks.append({"name": name, "matched": bool(evidence), "bound": bound, "evidence": evidence[:200]})
        if hit:
            matched_checkers.append(name)
    matched = bool(matched_checkers)

    record = {
        "vuln_id": vuln_id,
        "cve": str(entry.get("cve") or ""),
        "name": str(entry.get("name") or ""),
        "target": target,
        "mitre": str(entry.get("mitre") or ""),
        "service": str(entry.get("service") or ""),
        "port": str(entry.get("port") or ""),
        "severity": str(entry.get("severity") or "medium"),
        "status": "captured" if matched else "failed",
        "captured_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "expected_checkers": list(expected),
        "matched_checkers": matched_checkers,
        "checks": checks,
    }
    store_record(record, sessions_dir=sessions_dir)
    log.info("CTF capture %s -> %s", vuln_id, record["status"])
    if record["status"] == "captured":
        _publish_capture_outcome(record, sessions_dir=sessions_dir)
    else:
        _record_capture_experience(record, sessions_dir=sessions_dir)
    return record


def _record_capture_experience(record: dict, sessions_dir: str | Path | None = None) -> None:
    """Persist one capture outcome into the apt_distil experience ledger."""
    try:
        from modules.apt_distil.sources import record_ctf_capture

        record_ctf_capture(record, sessions_dir=sessions_dir)
    except Exception as exc:
        log.debug("ctf_capture experience skipped: %s", exc)


def _publish_capture_outcome(record: dict, sessions_dir: str | Path | None = None) -> None:
    """Fan the captured path out to the outcome bus and experience ledger.

    Args:
        record: The stored CTF record.
        sessions_dir: Sessions root override for isolated runs.
    """
    _record_capture_experience(record, sessions_dir=sessions_dir)
    try:
        from modules.outcome_bus import record_event

        record_event(
            kind="ctf_capture",
            target=str(record.get("target") or ""),
            metadata={
                "vuln_id": record.get("vuln_id"),
                "cve": record.get("cve"),
                "severity": record.get("severity"),
                "artifacts": [str(Path(CTF_DIRNAME) / record.get("vuln_id", "") / RECORD_NAME)],
            },
        )
    except Exception as exc:
        log.debug("ctf_capture outcome skipped: %s", exc)


def record_path(vuln_id: str, sessions_dir: str | Path | None = None) -> Path:
    """Return the record file path for one vulnerability.

    Args:
        vuln_id: Gym vulnerability id.
        sessions_dir: Optional sessions directory override.

    Returns:
        The per-vuln record JSON path.
    """
    return output_dir(sessions_dir) / _safe_dir(vuln_id) / RECORD_NAME


def _safe_dir(vuln_id: str) -> str:
    """Sanitise a vuln id into a directory name.

    Args:
        vuln_id: Raw vulnerability id.

    Returns:
        A slug limited to alphanumerics, dash and underscore.
    """
    slug = re.sub(r"[^a-zA-Z0-9_.-]", "_", str(vuln_id or "unknown"))
    return slug[:80] or "unknown"


def store_record(record: dict, sessions_dir: str | Path | None = None) -> Path:
    """Persist one capture record atomically.

    Args:
        record: Record dict from :func:`capture`.
        sessions_dir: Optional sessions directory override.

    Returns:
        The record file path written.
    """
    path = record_path(str(record.get("vuln_id") or "unknown"), sessions_dir=sessions_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def list_records(sessions_dir: str | Path | None = None) -> dict[str, dict]:
    """Return every stored CTF record keyed by vuln id.

    Args:
        sessions_dir: Optional sessions directory override.

    Returns:
        Mapping ``vuln_id -> record``.
    """
    root = output_dir(sessions_dir)
    records: dict[str, dict] = {}
    if not root.is_dir():
        return records
    for record_file in sorted(root.glob(f"*/{RECORD_NAME}")):
        try:
            data = json.loads(record_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("vuln_id"):
                records[str(data["vuln_id"])] = data
        except (OSError, json.JSONDecodeError):
            continue
    return records


def summary(sessions_dir: str | Path | None = None) -> dict:
    """Aggregate capture stats for the report pipeline.

    Args:
        sessions_dir: Optional sessions directory override.

    Returns:
        Dict with count/status/cve/severity breakdowns and the records.
    """
    records = list_records(sessions_dir)
    status_counts: dict[str, int] = {}
    severity_counts: dict[str, int] = {}
    cves: list[str] = []
    for record in records.values():
        status_counts[record["status"]] = status_counts.get(record["status"], 0) + 1
        severity_counts[record["severity"]] = severity_counts.get(record["severity"], 0) + 1
        if record.get("cve"):
            cves.append(record["cve"])
    return {
        "total": len(records),
        "status": status_counts,
        "severity": severity_counts,
        "cves": sorted(set(cves)),
        "records": records,
    }


def _gather_evidence(candidates: list[Path]) -> str:
    """Concatenate candidate evidence files for checker verification.

    Args:
        candidates: Text files to scan.

    Returns:
        The concatenated text (capped) for :func:`capture`.
    """
    import itertools

    parts: list[str] = []
    budget = 200_000
    for path in itertools.islice(
        sorted(candidates, key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True), 50
    ):
        try:
            if path.is_file() and path.stat().st_size <= budget:
                parts.append(path.read_text(errors="replace"))
        except OSError:
            continue
    return "\n".join(parts)


def _cli_capture(argv: list[str]) -> int:
    """CLI entry: verify a vector from staged evidence files.

    Usage:
        python3 modules/ctf_capture.py capture <vuln_id> <target>
               [--output-file PATH] [--search-base DIR ...]

    Without ``--output-file`` the command scans ``--search-base`` trees
    (default ``sessions/``) for text files and verifies the aggregate.

    Args:
        argv: Raw CLI arguments after the script name.

    Returns:
        Process exit code (0 captured, 1 failed, 2 usage error).
    """
    import argparse

    parser = argparse.ArgumentParser(prog="ctf_capture")
    sub = parser.add_subparsers(dest="action", required=True)
    cap = sub.add_parser("capture", help="Verify and record one gym vector")
    cap.add_argument("vuln_id")
    cap.add_argument("target")
    cap.add_argument("--output-file", default="", help="Direct evidence text file")
    cap.add_argument("--search-base", action="append", default=[], help="Directory trees to scan")
    cap.add_argument("--sessions-dir", default="sessions")
    cap.add_argument("--json-out", action="store_true")
    rep = sub.add_parser("report", help="Print the capture summary")
    rep.add_argument("--sessions-dir", default="sessions")

    args_parsed = parser.parse_args(argv)
    if args_parsed.action == "report":
        print(json.dumps(summary(args_parsed.sessions_dir), indent=2))
        return 0
    bases = args_parsed.search_base or [args_parsed.sessions_dir]
    output_dir(args_parsed.sessions_dir).mkdir(parents=True, exist_ok=True)
    if args_parsed.output_file:
        blob = (
            Path(args_parsed.output_file).read_text(errors="replace") if Path(args_parsed.output_file).is_file() else ""
        )
    else:
        candidates: list[Path] = []
        for base in bases:
            tree = Path(base)
            if tree.is_file():
                candidates.append(tree)
                continue
            candidates.extend(tree.glob("**/*.txt") if tree.is_dir() else [])
        blob = _gather_evidence(candidates)
    record = capture(
        args_parsed.vuln_id,
        args_parsed.target,
        output=blob,
        sessions_dir=args_parsed.sessions_dir,
    )
    if args_parsed.json_out:
        print(json.dumps(record, indent=2))
    print(f"ctf_capture: {args_parsed.vuln_id} -> {record['status']}")
    return 0 if record["status"] == "captured" else 1


if __name__ == "__main__":
    import sys

    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)
    sys.exit(_cli_capture(sys.argv[1:]))
