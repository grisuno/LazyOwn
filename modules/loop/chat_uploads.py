"""Safe operator chat attachment storage for the loop console.

Uploaded files belong to a task, chat session or staging draft. Names are
basenames only, stored under ``sessions/lazy/uploads/<scope>/<owner>/uploads``
with collision-safe suffixes, atomic writes and a bounded size/count envelope.
The returned absolute paths can be referenced directly by chat, hints or
planner intents.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from core.paths import realpath_within_base
from modules.loop import paths

MAX_FILES = 10
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
SCOPES = frozenset({"task", "session", "staging"})
_OWNER_RE = re.compile(r"^[A-Za-z0-9_-]{1,120}$")


def _root(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else paths.STORE_DIR / "uploads"
    base.mkdir(parents=True, exist_ok=True)
    try:
        base.chmod(0o700)
    except OSError:
        pass
    return Path(os.path.realpath(str(base)))


def _safe_owner(owner: str) -> str:
    value = str(owner or "").strip()
    if not _OWNER_RE.fullmatch(value):
        raise ValueError("invalid attachment owner id")
    return value


def _safe_filename(filename: str) -> str:
    name = Path(str(filename or "").replace("\\", "/")).name.strip()
    if not name or name in (".", "..") or "\x00" in name:
        raise ValueError("invalid attachment filename")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in name):
        raise ValueError("invalid attachment filename")
    if len(name) > 200:
        stem = Path(name).stem[:160]
        suffix = Path(name).suffix[:32]
        name = stem + suffix
    return name


def _unique_path(directory: Path, name: str) -> Path:
    try:
        candidate = Path(realpath_within_base(str(directory), name))
    except PermissionError as exc:
        raise ValueError("invalid attachment filename") from exc
    if not candidate.exists():
        return candidate
    stem = Path(name).stem
    suffix = Path(name).suffix
    for index in range(1, 10_000):
        try:
            candidate = Path(realpath_within_base(str(directory), f"{stem}-{index}{suffix}"))
        except PermissionError as exc:
            raise ValueError("invalid attachment filename") from exc
        if not candidate.exists():
            return candidate
    raise ValueError("too many attachment name collisions")


def save_uploads(
    files: list[tuple[str, bytes]],
    *,
    scope: str = "task",
    owner: str = "staging",
    root: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Persist uploaded files under the safe attachment tree."""
    scope_name = str(scope or "task").strip().lower()
    if scope_name not in SCOPES:
        raise ValueError("scope must be task, session or staging")
    owner_id = _safe_owner(owner)
    items = list(files or [])
    if not items:
        raise ValueError("file is required")
    if len(items) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} files per upload")
    prepared: list[tuple[str, bytes]] = []
    total = 0
    for filename, data in items:
        name = _safe_filename(filename)
        payload = bytes(data or b"")
        if len(payload) > MAX_FILE_BYTES:
            raise ValueError(f"attachment exceeds {MAX_FILE_BYTES} bytes: {name}")
        total += len(payload)
        if total > MAX_TOTAL_BYTES:
            raise ValueError(f"upload exceeds {MAX_TOTAL_BYTES} bytes")
        prepared.append((name, payload))
    base = _root(root)
    try:
        directory = Path(realpath_within_base(str(base), f"{scope_name}/{owner_id}/uploads"))
    except PermissionError as exc:
        raise ValueError("invalid attachment destination") from exc
    directory.mkdir(parents=True, exist_ok=True)
    try:
        directory.chmod(0o700)
    except OSError:
        pass
    results: list[dict[str, Any]] = []
    for name, payload in prepared:
        dest = _unique_path(directory, name)
        fd, temp_name = tempfile.mkstemp(prefix=".upl_", dir=str(directory))
        tmp = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                tmp.chmod(0o600)
            except OSError:
                pass
            tmp.replace(dest)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        relative = "uploads/" + dest.name
        results.append(
            {
                "name": dest.name,
                "path": relative,
                "size": len(payload),
                "abs": str(dest),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    return results


def compose_manifest(text: str, attachments: list[dict[str, Any]] | None = None) -> str:
    """Append a bounded attachment manifest to an operator message."""
    items = list(attachments or [])
    if not items:
        return str(text or "")
    lines = [str(text or "").rstrip(), "", "Attached files:"]
    for item in items[:MAX_FILES]:
        lines.append(f"- {item.get('abs') or item.get('path', '')} ({int(item.get('size', 0) or 0)} bytes)")
    return "\n".join(lines).strip()


__all__ = [
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "MAX_TOTAL_BYTES",
    "SCOPES",
    "compose_manifest",
    "save_uploads",
]
