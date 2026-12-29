"""Safe skill archive import for the loop Skills console.

Uploaded zip archives are untrusted input: only regular files using Python's
supported compression methods are admitted, encrypted entries and symlinks are
rejected, traversal is refused, expansion is capped, and extraction happens in
a staging directory before an atomic move into the repository skills tree.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from core.errors import SecurityViolation
from core.paths import realpath_within_base

MAX_ZIP_BYTES = 4 * 1024 * 1024
MAX_FILES = 200
MAX_UNCOMPRESSED = 20 * 1024 * 1024
_ALLOWED_METHODS = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA}
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "skills"


def _safe_name(name: str) -> str:
    raw = str(name or "").strip().replace("\\", "/")
    if raw.startswith("/") or "\x00" in raw:
        raise ValueError("archive entry has an absolute path")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw):
        raise ValueError("archive entry contains control characters")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ValueError("archive entry traverses outside the skill folder")
    return "/".join(parts)


def _slug(value: str) -> str:
    text = _SLUG_RE.sub("_", str(value or "").strip().lower()[:512]).strip("_")
    return text[:64] or "uploaded_skill"


def _entries(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str]]:
    out: list[tuple[zipfile.ZipInfo, str]] = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = _safe_name(info.filename)
        if not name or name.startswith("__MACOSX/") or "/__MACOSX/" in name or name.endswith("/.DS_Store"):
            continue
        if info.flag_bits & 0x1:
            raise ValueError(f"encrypted zip entry is not supported: {name}")
        if info.compress_type not in _ALLOWED_METHODS:
            raise ValueError(f"unsupported zip compression method {info.compress_type} for {name}")
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError(f"symlink archive entry is not allowed: {name}")
        out.append((info, name))
    return out


def import_zip(
    payload: bytes,
    *,
    skills_dir: Path | str | None = None,
    name: str = "",
    overwrite: bool = False,
    conflict: str = "suffix",
) -> dict[str, Any]:
    """Validate and install one uploaded skill zip archive.

    Args:
        payload: Raw zip bytes.
        skills_dir: Target skills root (defaults to repository ``skills/``).
        name: Optional skill folder name; inferred from a common archive root
            or fallback timestamp-free name when omitted.

    Returns:
        Mapping with ``skill``, ``path`` and ``files`` count.

    Raises:
        ValueError: Malformed, encrypted, oversized or traversal archive.
    """
    raw = bytes(payload or b"")
    if not raw:
        raise ValueError("uploaded archive is empty")
    if len(raw) > MAX_ZIP_BYTES:
        raise ValueError(f"uploaded archive exceeds {MAX_ZIP_BYTES} bytes")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid zip archive: {exc}") from exc
    with archive:
        entries = _entries(archive)
        if not entries:
            raise ValueError("archive contains no files")
        if len(entries) > MAX_FILES:
            raise ValueError(f"archive contains more than {MAX_FILES} files")
        total = sum(int(info.file_size) for info, _name in entries)
        if total > MAX_UNCOMPRESSED:
            raise ValueError(f"archive expands to more than {MAX_UNCOMPRESSED} bytes")
        names = [name for _info, name in entries]
        first_parts = {item.split("/", 1)[0] for item in names if "/" in item}
        common = next(iter(first_parts)) if len(first_parts) == 1 and all("/" in item for item in names) else ""
        root = _slug(name or common or Path(entries[0][0].filename).stem)
        root_dir = Path(skills_dir) if skills_dir is not None else _DEFAULT_ROOT
        root_dir = Path(os.path.realpath(str(root_dir)))
        root_dir.mkdir(parents=True, exist_ok=True)
        staging_parent = Path(tempfile.mkdtemp(prefix=".upload_", dir=str(root_dir)))
        try:
            try:
                target = Path(realpath_within_base(str(staging_parent), root))
            except SecurityViolation as exc:
                raise ValueError(f"archive root escapes the staging directory: {root}") from exc
            target.mkdir(parents=True, exist_ok=True)
            written = 0
            extracted_total = 0
            for info, entry_name in entries:
                relative = entry_name[len(common) + 1 :] if common and entry_name.startswith(common + "/") else entry_name
                try:
                    dest = Path(realpath_within_base(str(target), relative))
                except SecurityViolation as exc:
                    raise ValueError(f"archive entry escapes the skill directory: {entry_name}") from exc
                dest.parent.mkdir(parents=True, exist_ok=True)
                remaining = MAX_UNCOMPRESSED - extracted_total
                if remaining <= 0:
                    raise ValueError(f"archive expands to more than {MAX_UNCOMPRESSED} bytes")
                with archive.open(info) as source, dest.open("wb") as handle:
                    chunk = source.read(remaining + 1)
                    if len(chunk) > remaining:
                        raise ValueError(f"archive expands to more than {MAX_UNCOMPRESSED} bytes")
                    handle.write(chunk)
                extracted_total += len(chunk)
                try:
                    dest.chmod(0o644)
                except OSError:
                    pass
                written += 1
            if not (target / "SKILL.md").is_file():
                raise ValueError("skill archive must contain SKILL.md")
            root_dir_real = os.path.realpath(str(root_dir))
            final_unresolved = os.path.normpath(os.path.join(root_dir_real, root))
            if os.path.realpath(final_unresolved) != final_unresolved:
                raise ValueError("skill target must not traverse symlinks")
            try:
                final = Path(realpath_within_base(root_dir_real, root))
            except SecurityViolation as exc:
                raise ValueError(f"skill target escapes the skills directory: {root}") from exc
            if final.exists():
                if conflict == "error" and not overwrite:
                    raise ValueError(f"skill already exists: {root}")
                if overwrite:
                    backup_parent = Path(tempfile.mkdtemp(prefix=".replace_", dir=str(root_dir)))
                    try:
                        backup = Path(realpath_within_base(str(backup_parent), root))
                        final.rename(backup)
                        try:
                            target.rename(final)
                        except Exception:
                            backup.rename(final)
                            raise
                    finally:
                        shutil.rmtree(backup_parent, ignore_errors=True)
                    return {"skill": final.name, "path": str(final), "files": written, "replaced": True}
                suffix = 1
                while final.exists():
                    try:
                        final = Path(realpath_within_base(root_dir_real, f"{root}_{suffix}"))
                    except SecurityViolation as exc:
                        raise ValueError(f"skill target escapes the skills directory: {root}") from exc
                    suffix += 1
            target.rename(final)
            return {"skill": final.name, "path": str(final), "files": written}
        finally:
            shutil.rmtree(staging_parent, ignore_errors=True)


__all__ = ["MAX_FILES", "MAX_UNCOMPRESSED", "MAX_ZIP_BYTES", "import_zip"]
