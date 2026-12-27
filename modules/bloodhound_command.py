"""Canonical BloodHound collection command builder for loop and CLI use.

Builds the credentialed ``bloodhound-python`` command from the single
credential source and the payload context (target, domain, DC subdomain),
and repairs model-authored raw commands that lost their password or
used shell substitutions. No secrets are rendered into logs by callers.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_RAW_HEAD_RE = re.compile(r"^\s*(?:cd\s+[^&;]+\s*&&\s*)?(bloodhound-python|bloodhound\.py)\b")
_RAW_NOUN_RE = re.compile(r"^\s*(?:cd\s+[^&;]+\s*&&\s*)?bloodhound\s+-")
_FALLBACK_TAIL_RE = re.compile(r"\s*(?:2>&1\s*)?(?:\|\|?\s*echo\s+['\"]?BLOODHOUND_NOT_FOUND.*)?$", re.IGNORECASE)


def _clean(value: Any) -> str:
    """Return a stripped token without control characters."""
    text = str(value or "").strip()
    if any(ch in text for ch in ("\x00", "\n", "\r")):
        return ""
    return text


def _default_payload(payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return the payload mapping override or the live payload."""
    if payload is not None:
        return dict(payload)
    try:
        from core.config import load_payload

        return dict(load_payload() or {})
    except Exception:
        return {}


def _credential_record(
    target: str,
    *,
    payload: Mapping[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
):
    """Return the preferred credential record (password or hash), else None."""
    host = _clean(target)
    if not host:
        return None
    try:
        from core.credential_source import preferred_credential

        return preferred_credential(
            host,
            payload=_default_payload(payload),
            sessions_dir=sessions_dir,
            purpose="ldap",
            require_password=False,
        )
    except Exception:
        return None


def resolve_credentials(
    target: str,
    *,
    payload: Mapping[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
) -> tuple[str, str]:
    """Return canonical target credential pair from the single credential source."""
    record = _credential_record(target, payload=payload, sessions_dir=sessions_dir)
    if record is None or not record.username or not record.secret:
        return "", ""
    return _clean(record.username), _clean(record.secret)


def build_command(
    target: str,
    *,
    payload: Mapping[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
    username: str = "",
    password: str = "",
    domain: str = "",
    dc: str = "",
    collect: str = "all",
) -> str:
    """Build the canonical credentialed bloodhound-python command.

    Args:
        target: Target host (defaults to payload ``rhost``).
        payload: Payload mapping override.
        sessions_dir: Sessions directory for credential lookup.
        username: Optional explicit username.
        password: Optional explicit password.
        domain: Optional explicit AD domain (defaults to payload ``domain``).
        dc: Optional DC FQDN or short label (defaults to payload ``subdomain``).
        collect: Collection method (``all`` default).

    Returns:
        Shell-safe command line, or empty when required values are missing.
    """
    data = _default_payload(payload)
    host = _clean(target) or _clean(data.get("rhost"))
    user = _clean(username)
    secret = _clean(password)
    credential_kind = "password" if secret else ""
    if not user or not secret:
        record = _credential_record(host, payload=data, sessions_dir=sessions_dir)
        if record is not None and record.username and record.secret:
            user = _clean(record.username)
            secret = _clean(record.secret)
            credential_kind = record.kind or "password"
    domain_name = _clean(domain) or _clean(data.get("domain"))
    dc_value = _clean(dc) or _clean(data.get("subdomain"))
    if not host or not user or not secret or not domain_name:
        return ""
    parts = ["bloodhound-python", "-u", shlex.quote(user)]
    if credential_kind == "hash":
        parts.extend(["--hashes", shlex.quote(secret)])
    else:
        parts.extend(["-p", shlex.quote(secret)])
    parts.extend(["-d", shlex.quote(domain_name)])
    if dc_value:
        dc_fqdn = dc_value if "." in dc_value else f"{dc_value}.{domain_name}"
        parts.extend(["-gc", shlex.quote(dc_fqdn)])
    parts.extend(
        [
            "-ns",
            shlex.quote(host),
            "-c",
            shlex.quote(_clean(collect) or "all"),
            "--zip",
        ]
    )
    return " ".join(parts)


def is_raw_bloodhound(command: str) -> bool:
    """Return True when a command invokes raw bloodhound-python or raw flags."""
    text = str(command or "")
    return bool(_RAW_HEAD_RE.match(text) or _RAW_NOUN_RE.match(text))


def repair_command(
    command: str,
    target: str = "",
    *,
    payload: Mapping[str, Any] | None = None,
    sessions_dir: str | Path | None = None,
) -> tuple[str, str]:
    """Replace a raw BloodHound command with the canonical credentialed form.

    Model-authored scripts often interpolate an empty password or shell
    substitution (``-p $(cat ...)``), yielding argparse's
    ``argument -p/--password: expected one argument``. A canonical command
    is used only when credentials and domain context resolve; otherwise
    the original command is returned untouched.

    Args:
        command: Proposed command line.
        target: Authorized target override.
        payload: Payload mapping override.
        sessions_dir: Sessions directory for credential lookup.

    Returns:
        ``(command, reason)``; reason is empty when nothing changed.
    """
    raw = str(command or "")
    if not is_raw_bloodhound(raw):
        return raw, ""
    data = _default_payload(payload)
    host = _clean(target) or ""
    if not host:
        try:
            tokens = shlex.split(raw.split("||", 1)[0].split("&&", 1)[-1])
        except ValueError:
            tokens = []
        for index, token in enumerate(tokens):
            if token in ("-ns", "-dc", "--nameserver") and index + 1 < len(tokens):
                host = _clean(tokens[index + 1])
                break
    if not host:
        host = _clean(data.get("rhost"))
    canonical = build_command(host, payload=data, sessions_dir=sessions_dir)
    if not canonical:
        return raw, ""
    base = Path(sessions_dir) if sessions_dir else Path("sessions")
    return (
        f"cd {shlex.quote(str(base))} && {canonical}",
        "replaced raw bloodhound command with canonical credentialed form",
    )


__all__ = [
    "build_command",
    "is_raw_bloodhound",
    "repair_command",
    "resolve_credentials",
]
