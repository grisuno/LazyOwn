"""On-disk state for the feed engine.

Layout under ``sessions/feeds/`` (git-ignored engagement state):

  ``<name>.json``       parsed rows: ``{name, generated_at, sources, count, rows}``
  ``meta.json``         per-URL HTTP cache metadata (ETag, Last-Modified, sha256)
  ``raw/<slug>``        raw downloaded documents
  ``staged/<id>/``      exploit artefacts an operator staged for review

Every write is atomic (temp file + replace) and meta updates take a
cross-process lock, so a crashed sync never leaves a half-written artefact
and two loops never corrupt the cache index. Reads are size-capped and
fail-soft: a missing or corrupt artefact reads as empty.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from core.atomic_store import file_lock, write_text_atomic
from core.paths import realpath_within_base

BASE_DIR = Path(__file__).resolve().parent.parent.parent
FEED_DIR = BASE_DIR / "sessions" / "feeds"
META_NAME = "meta.json"
MAX_ARTEFACT_BYTES = 2 * 1024 * 1024 * 1024

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def feed_dir() -> Path:
    """Return the feed state directory, creating it when possible.

    Returns:
        The ``sessions/feeds`` path.
    """
    try:
        FEED_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return FEED_DIR


def slug(text: str) -> str:
    """Return a filesystem-safe token for a URL or identifier.

    Args:
        text: Raw text.

    Returns:
        Collapsed ``[A-Za-z0-9._-]`` token, bounded to 120 characters.
    """
    token = _SLUG_RE.sub("_", str(text or "")).strip("._")
    return token[:120] or "item"


def artifact_path(name: str) -> Path:
    """Return the parsed-rows artefact path of one feed.

    Args:
        name: Feed name.

    Returns:
        ``sessions/feeds/<name>.json``.
    """
    root = os.path.realpath(str(feed_dir()))
    return Path(realpath_within_base(root, f"{slug(name)}.json"))


def raw_path(url: str) -> Path:
    """Return the raw-document cache path for one URL.

    Args:
        url: Source URL.

    Returns:
        ``sessions/feeds/raw/<slug>``.
    """
    root = Path(os.path.realpath(str(feed_dir()))) / "raw"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return Path(realpath_within_base(str(root), slug(url)))


def staged_dir(identifier: str) -> Path:
    """Return the staging directory of one stock item.

    Args:
        identifier: Stock id.

    Returns:
        ``sessions/feeds/staged/<id>``.
    """
    root = Path(os.path.realpath(str(feed_dir()))) / "staged"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return Path(realpath_within_base(str(root), slug(identifier)))


def _read_json(path: Path, cap: int = MAX_ARTEFACT_BYTES) -> Any:
    """Read one JSON file under a byte cap, None on any failure."""
    try:
        if path.stat().st_size > cap:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_doc(name: str) -> dict[str, Any] | None:
    """Return the parsed artefact document of one feed.

    Args:
        name: Feed name.

    Returns:
        The artefact mapping, or None when absent or unreadable.
    """
    doc = _read_json(artifact_path(name))
    return doc if isinstance(doc, dict) else None


def load_rows(name: str, cap: int = MAX_ARTEFACT_BYTES) -> list[dict[str, Any]]:
    """Return the parsed rows of one feed.

    Args:
        name: Feed name.
        cap: Maximum artefact size in bytes.

    Returns:
        Row list; empty when the feed was never synced or is unreadable.
    """
    doc = _read_json(artifact_path(name), cap=cap)
    rows = doc.get("rows") if isinstance(doc, dict) else None
    return [row for row in rows or [] if isinstance(row, dict)]


def save_rows(name: str, rows: list[dict[str, Any]], sources: list[str] | None = None) -> Path:
    """Persist one feed's parsed rows atomically.

    Args:
        name: Feed name.
        rows: Parser output rows.
        sources: URLs that produced the rows.

    Returns:
        The artefact path.

    Raises:
        OSError: When the write fails.
    """
    path = artifact_path(name)
    doc = {
        "name": name,
        "generated_at": int(time.time()),
        "sources": list(sources or []),
        "count": len(rows),
        "rows": rows,
    }
    write_text_atomic(path, json.dumps(doc, ensure_ascii=False))
    return path


def meta_all() -> dict[str, dict[str, Any]]:
    """Return the HTTP cache metadata of every tracked URL.

    Returns:
        Mapping URL -> metadata dict.
    """
    doc = _read_json(feed_dir() / META_NAME, cap=64 * 1024 * 1024)
    return doc if isinstance(doc, dict) else {}


def meta_for(url: str) -> dict[str, Any]:
    """Return the cached HTTP metadata of one URL.

    Args:
        url: Source URL.

    Returns:
        Metadata mapping (possibly empty).
    """
    row = meta_all().get(str(url))
    return row if isinstance(row, dict) else {}


def update_meta(url: str, **fields: Any) -> None:
    """Merge fields into one URL's HTTP cache metadata under a file lock.

    Args:
        url: Source URL.
        **fields: Values to merge (``etag``, ``last_modified``, ``fetched_at``,
            ``sha256``, ``bytes``).
    """
    path = feed_dir() / META_NAME
    try:
        with file_lock(path, timeout=30.0):
            doc = meta_all()
            row = dict(doc.get(str(url)) or {})
            row.update({key: value for key, value in fields.items() if value is not None})
            doc[str(url)] = row
            write_text_atomic(path, json.dumps(doc))
    except (OSError, TimeoutError):
        pass


def sha256(payload: bytes) -> str:
    """Return the hex SHA-256 digest of a payload.

    Args:
        payload: Raw bytes.

    Returns:
        Lower-case hex digest.
    """
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "FEED_DIR",
    "MAX_ARTEFACT_BYTES",
    "artifact_path",
    "feed_dir",
    "load_doc",
    "load_rows",
    "meta_all",
    "meta_for",
    "raw_path",
    "save_rows",
    "sha256",
    "slug",
    "staged_dir",
    "update_meta",
]
