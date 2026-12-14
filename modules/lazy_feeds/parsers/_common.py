"""Shared decoding helpers for the feed parsers.

Pure functions only: decompression sniffing, bounded JSON/CSV/zip reading,
text clipping and date normalisation. Every helper degrades to empty data on
malformed input so one broken feed document never takes the sync down.
"""

from __future__ import annotations

import gzip
import io
import json
import zipfile
from collections.abc import Iterator
from typing import Any

GZIP_MAGIC = b"\x1f\x8b"
ZIP_MAGIC = b"PK\x03\x04"
DEFAULT_CLIP = 4000
MAX_ZIP_MEMBERS = 200_000
MAX_ZIP_MEMBER_BYTES = 64 * 1024 * 1024


def text(payload: bytes) -> str:
    """Decode bytes as UTF-8 with replacement."""
    return (payload or b"").decode("utf-8", "replace")


def gunzip_if_needed(payload: bytes) -> bytes:
    """Return the payload decompressed when it carries the gzip magic."""
    raw = payload or b""
    if raw[:2] == GZIP_MAGIC:
        try:
            return gzip.decompress(raw)
        except (OSError, ValueError):
            return b""
    return raw


def is_zip(payload: bytes) -> bool:
    """Return True when the payload starts like a zip archive."""
    return (payload or b"")[:4] == ZIP_MAGIC


def load_json(payload: bytes) -> Any:
    """Parse JSON (gunzipping when needed), None on malformed input."""
    try:
        return json.loads(gunzip_if_needed(payload).decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return None


def iter_jsonl(payload: bytes) -> Iterator[Any]:
    """Yield parsed JSON lines, skipping malformed lines."""
    for line in text(gunzip_if_needed(payload)).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            yield json.loads(line)
        except ValueError:
            continue


def zip_members(
    payload: bytes,
    *,
    suffix: str = ".json",
    max_members: int = MAX_ZIP_MEMBERS,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
) -> list[tuple[str, bytes]]:
    """Read a zip archive into ``(name, bytes)`` members.

    Args:
        payload: Zip bytes.
        suffix: Only keep members ending with this suffix ('' keeps all).
        max_members: Hard member-count cap.
        max_member_bytes: Per-member byte cap.

    Returns:
        Member list; empty on a malformed archive.
    """
    out: list[tuple[str, bytes]] = []
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except (zipfile.BadZipFile, OSError, ValueError):
        return out
    with archive:
        for name in archive.namelist()[:max_members]:
            if suffix and not name.endswith(suffix):
                continue
            try:
                info = archive.getinfo(name)
                if info.file_size > max_member_bytes:
                    continue
                out.append((name, archive.read(name)))
            except (KeyError, OSError, zipfile.BadZipFile, ValueError):
                continue
    return out


def clip(value: Any, limit: int = DEFAULT_CLIP) -> str:
    """Return a whitespace-collapsed, length-bounded string."""
    text_value = " ".join(str(value or "").split())
    return text_value if len(text_value) <= limit else text_value[: limit - 1] + "…"


def norm_date(value: Any) -> str:
    """Normalise a date to ``YYYY-MM-DDTHH:MM:SS`` when a prefix is known."""
    raw = str(value or "").strip()
    if len(raw) >= 19:
        return raw[:19]
    if len(raw) >= 10:
        return f"{raw[:10]}T00:00:00"
    return raw


def as_float(value: Any, default: float = 0.0) -> float:
    """Parse a float, returning the default on failure."""
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def as_int(value: Any, default: int = 0) -> int:
    """Parse an int, returning the default on failure."""
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def truthy(value: Any) -> bool:
    """Interpret the mixed boolean spellings STIX and CSV sources use."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes")


__all__ = [
    "DEFAULT_CLIP",
    "as_float",
    "as_int",
    "clip",
    "gunzip_if_needed",
    "is_zip",
    "iter_jsonl",
    "load_json",
    "norm_date",
    "text",
    "truthy",
    "zip_members",
]
