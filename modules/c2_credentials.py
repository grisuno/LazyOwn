"""Single source of truth for the live C2 operator credentials.

The running C2 writes ``.c2_credentials.txt`` on boot, after any
``rotate_c2_creds_on_boot`` rotation. Every consumer that authenticates
to the C2 (beacon builder, handoff, BOF delivery, MCP, shell builders)
reads that file, so a rotation can never leave a stale password in a
secondary store.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CREDENTIALS_FILE = REPO_ROOT / ".c2_credentials.txt"
FILE_MODE = 0o600
USERNAME_PREFIX = "USERNAME="
PASSWORD_PREFIX = "PASSWORD="


def credentials_path(path: str | Path | None = None) -> Path:
    """Resolve the credentials file path.

    Args:
        path: Optional explicit path override, used by tests and
            non-default checkouts.

    Returns:
        The absolute credentials file path.
    """
    return Path(path) if path is not None else CREDENTIALS_FILE


def read_credentials(path: str | Path | None = None) -> tuple[str, str]:
    """Parse the live C2 ``(username, password)`` pair.

    Args:
        path: Optional explicit credentials path.

    Returns:
        The pair from ``.c2_credentials.txt``, or ``("", "")`` when the
        file is missing, unreadable or incomplete.
    """
    target = credentials_path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return "", ""
    user = password = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith(USERNAME_PREFIX):
            user = line[len(USERNAME_PREFIX) :].strip()
        elif line.startswith(PASSWORD_PREFIX):
            password = line[len(PASSWORD_PREFIX) :].strip()
    if not user or not password:
        return "", ""
    return user, password


def write_credentials(username: str, password: str, path: str | Path | None = None) -> Path:
    """Atomically persist the live C2 operator credentials owner-only.

    Args:
        username: Effective C2 username.
        password: Effective C2 password.
        path: Optional explicit credentials path.

    Returns:
        The written credentials file path.

    Raises:
        OSError: When the file cannot be written.
    """
    target = credentials_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    payload = (
        f"# LazyOwn C2 Credentials - Generated {datetime.now(UTC).isoformat()}\n"
        f"{USERNAME_PREFIX}{username}\n"
        f"{PASSWORD_PREFIX}{password}\n"
    )
    try:
        temporary.write_text(payload, encoding="utf-8")
        os.chmod(temporary, FILE_MODE)
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass
    return target


def resolve_credentials(
    payload: dict | None = None,
    path: str | Path | None = None,
) -> tuple[str, str]:
    """Return the live pair, falling back to payload only when no file exists.

    Args:
        payload: Optional payload mapping used for first-boot bootstrap.
        path: Optional explicit credentials path.

    Returns:
        The live credentials pair; empty strings when neither source has
        a complete pair.
    """
    user, password = read_credentials(path)
    if user and password:
        return user, password
    data = payload or {}
    return (
        str(data.get("c2_user", "") or "").strip(),
        str(data.get("c2_pass", "") or "").strip(),
    )


def scrub_lab_credentials(path: str | Path | None = None) -> None:
    """Remove credential fields from the lab state mirror.

    Args:
        path: Optional explicit ``sessions/c2_lab.json`` path.
    """
    import json

    target = Path(path) if path is not None else REPO_ROOT / "sessions" / "c2_lab.json"
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    changed = False
    for key in ("user", "password"):
        if key in data:
            data.pop(key, None)
            changed = True
    if changed:
        try:
            target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass


__all__ = [
    "CREDENTIALS_FILE",
    "credentials_path",
    "read_credentials",
    "resolve_credentials",
    "scrub_lab_credentials",
    "write_credentials",
]
