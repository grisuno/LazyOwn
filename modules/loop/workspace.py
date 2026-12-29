"""Safe task workspace browser for the autonomous loop operator UI.

The root directory, size limits and delete policy are resolved from
``orchestrator.loop_intel.workspace``. Every path is resolved under the
configured root with realpath containment; absolute paths, traversal and
symlink escapes are rejected before any filesystem operation.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from core.paths import realpath_within_base
from modules.loop import paths

DEFAULT_ROOT = "workspace"
DEFAULT_MAX_FILE_BYTES = 2_000_000
DEFAULT_MAX_LIST = 500


def _config() -> dict[str, Any]:
    defaults = {
        "enabled": True,
        "root": DEFAULT_ROOT,
        "max_file_bytes": DEFAULT_MAX_FILE_BYTES,
        "max_list": DEFAULT_MAX_LIST,
        "allow_delete": False,
    }
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("workspace") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    defaults["allow_delete"] = bool(defaults.get("allow_delete", False))
    for key, fallback, minimum in (
        ("max_file_bytes", DEFAULT_MAX_FILE_BYTES, 1024),
        ("max_list", DEFAULT_MAX_LIST, 1),
    ):
        try:
            defaults[key] = max(minimum, int(defaults.get(key, fallback) or fallback))
        except (TypeError, ValueError):
            defaults[key] = fallback
    defaults["root"] = str(defaults.get("root", DEFAULT_ROOT) or DEFAULT_ROOT)
    return defaults


def max_file_bytes() -> int:
    """Return the configured maximum workspace file size in bytes."""
    return int(_config()["max_file_bytes"])


def _root() -> Path:
    cfg = _config()
    raw = Path(cfg["root"]).expanduser()
    base = raw if raw.is_absolute() else (paths.STORE_DIR / raw)
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base.resolve()


def _contained(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_path(relative: str = "", *, must_exist: bool = False) -> Path:
    """Resolve a workspace-relative path safely.

    Args:
        relative: Workspace-relative file or directory path.
        must_exist: Require the target to exist.

    Returns:
        Absolute resolved path inside the workspace root.

    Raises:
        ValueError: Path is absolute, traverses outside the root or is missing.
    """
    raw = str(relative or "").strip()
    if "\x00" in raw or raw.startswith("/") or "\\" in raw:
        raise ValueError("workspace path must be relative")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw):
        raise ValueError("workspace path contains control characters")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ValueError("workspace path traversal is forbidden")
    root = _root()
    if not parts:
        if must_exist and not os.path.isdir(str(root)):
            raise ValueError("workspace path does not exist")
        return root
    try:
        candidate = Path(realpath_within_base(str(root), "/".join(parts)))
    except PermissionError as exc:
        raise ValueError("workspace path escapes the workspace root") from exc
    if must_exist and not os.path.exists(str(candidate)):
        raise ValueError(f"workspace path does not exist: {raw}")
    return candidate


def _relative(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root)).replace(os.sep, "/")
    except ValueError:
        return ""


def list_dir(relative: str = "") -> dict[str, Any]:
    """List one workspace directory with bounded entries.

    Args:
        relative: Workspace-relative directory path (empty for root).

    Returns:
        Mapping with ``path`` and ``items`` sorted directories first by name.
    """
    if not _config()["enabled"]:
        raise ValueError("workspace browser is disabled")
    root = _root()
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    target = resolve_path(relative, must_exist=True)
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    if not target.is_dir():
        raise ValueError("workspace path is not a directory")
    limit = int(_config()["max_list"])
    items: list[dict[str, Any]] = []
    try:
        entries = list(target.iterdir())
    except OSError as exc:
        raise ValueError(f"cannot list workspace directory: {exc}") from exc
    entries.sort(key=lambda item: (not item.is_dir(), item.name.lower()))
    for entry in entries[:limit]:
        try:
            resolved = entry.resolve()
            if not _contained(resolved, root):
                continue
            stat = entry.stat()
        except OSError:
            continue
        items.append(
            {
                "name": entry.name,
                "path": _relative(entry, root),
                "kind": "dir" if entry.is_dir() else "file",
                "size": int(stat.st_size) if entry.is_file() else 0,
                "mtime": float(stat.st_mtime),
            }
        )
    return {"path": _relative(target, root), "items": items, "truncated": len(entries) > limit}


def read_text(relative: str) -> dict[str, Any]:
    """Read a UTF-8 text file within the workspace size cap.

    Args:
        relative: Workspace-relative file path.

    Returns:
        Mapping with ``path``, ``content``, ``size`` and ``mtime``.
    """
    if not _config()["enabled"]:
        raise ValueError("workspace browser is disabled")
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    target = resolve_path(relative, must_exist=True)
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    if target.is_dir():
        raise ValueError("workspace path is a directory")
    if not target.is_file():
        raise ValueError("workspace path is not a regular file")
    max_bytes = max_file_bytes()
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    stat = target.stat()
    if int(stat.st_size) > max_bytes:
        raise ValueError(f"file exceeds workspace size limit ({max_bytes} bytes)")
    try:
        # codeql[py/path-injection] target is confined by resolve_path under the workspace root
        content = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ValueError(f"cannot read workspace file: {exc}") from exc
    return {
        "path": _relative(target, _root()),
        "content": content,
        "size": int(stat.st_size),
        "mtime": float(stat.st_mtime),
    }


def write_bytes(relative: str, data: bytes) -> dict[str, Any]:
    """Write bytes to a workspace file atomically under the size cap.

    Args:
        relative: Workspace-relative destination path.
        data: Bytes to persist.

    Returns:
        Mapping with ``path``, ``size`` and ``mtime``.
    """
    cfg = _config()
    if not cfg["enabled"]:
        raise ValueError("workspace browser is disabled")
    if len(data) > int(cfg["max_file_bytes"]):
        raise ValueError(f"file exceeds workspace size limit ({cfg['max_file_bytes']} bytes)")
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    target = resolve_path(relative)
    if target == _root():
        raise ValueError("workspace root is not a file")
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    if target.exists() and target.is_dir():
        raise ValueError("workspace path is a directory")
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    if target.is_symlink():
        raise ValueError("refusing to overwrite a symlink")
    # codeql[py/path-injection] target parent is confined by resolve_path under the workspace root
    target.parent.mkdir(parents=True, exist_ok=True)
    # codeql[py/path-injection] temp is created inside the confined target parent
    fd, temp_name = tempfile.mkstemp(prefix=".lz_ws_", dir=str(target.parent))
    try:
        # codeql[py/path-injection] temp_name is created by mkstemp inside the workspace root
        os.chmod(temp_name, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        # codeql[py/path-injection] target and temp_name are confined siblings inside the workspace root
        os.replace(temp_name, target)
    except Exception:
        try:
            # codeql[py/path-injection] temp_name is created by mkstemp inside the workspace root
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    stat = target.stat()
    return {"path": _relative(target, _root()), "size": int(stat.st_size), "mtime": float(stat.st_mtime)}


def write_text(relative: str, content: str) -> dict[str, Any]:
    """Write UTF-8 text to a workspace file atomically."""
    return write_bytes(relative, str(content or "").encode("utf-8"))


def mkdir(relative: str) -> dict[str, Any]:
    """Create a workspace directory."""
    if not _config()["enabled"]:
        raise ValueError("workspace browser is disabled")
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    target = resolve_path(relative)
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    target.mkdir(parents=True, exist_ok=True)
    return {"path": _relative(target, _root()), "kind": "dir"}


def delete(relative: str, *, recursive: bool = False) -> dict[str, Any]:
    """Delete one workspace file or directory when deletion is enabled."""
    cfg = _config()
    if not cfg["enabled"]:
        raise ValueError("workspace browser is disabled")
    if not cfg["allow_delete"]:
        raise PermissionError("workspace delete is disabled (set orchestrator.loop_intel.workspace.allow_delete=true)")
    root = _root()
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    target = resolve_path(relative, must_exist=True)
    if target == root:
        raise ValueError("refusing to delete the workspace root")
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    if target.is_symlink() or target.is_file():
        # codeql[py/path-injection] target is confined by resolve_path under the workspace root
        target.unlink()
    elif target.is_dir():
        if any(target.iterdir()) and not recursive:
            raise ValueError("directory is not empty")
        if recursive:
            import shutil

            # codeql[py/path-injection] target is confined by resolve_path under the workspace root
            shutil.rmtree(target)
        else:
            # codeql[py/path-injection] target is confined by resolve_path under the workspace root
            target.rmdir()
    return {"path": _relative(target, root), "deleted": True}


def file_path(relative: str) -> tuple[Path, str]:
    """Return an existing workspace file path and its display name."""
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    target = resolve_path(relative, must_exist=True)
    # codeql[py/path-injection] target is confined by resolve_path under the workspace root
    if target.is_dir():
        raise ValueError("workspace path is a directory")
    if not target.is_file():
        raise ValueError("workspace path is not a regular file")
    return target, target.name


__all__ = [
    "delete",
    "file_path",
    "list_dir",
    "max_file_bytes",
    "mkdir",
    "read_text",
    "resolve_path",
    "write_bytes",
    "write_text",
]
