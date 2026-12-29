"""Filesystem skill manager for the loop console.

Skill directories are untrusted editor input: names follow the agentskills
lowercase-hyphen contract, relative paths reject separators, control/format
characters and traversal, symlinks are refused, writes are atomic and bounded,
and deletion only removes directories that carry a SKILL.md marker.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml

NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
MAX_PATH_LEN = 512
MAX_FILE_BYTES = 2 * 1024 * 1024
_BLOCKED = set('\\%#?*:"<>|')
_DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "skills"


def _root(root: Path | str | None = None) -> Path:
    if root is not None:
        target = Path(root)
    else:
        env = str(os.environ.get("LAZYOWN_SKILLS_DIR", "") or "").strip()
        target = Path(env) if env else _DEFAULT_ROOT
    target.mkdir(parents=True, exist_ok=True)
    # codeql[py/path-injection] base is canonicalised before any untrusted path is joined
    return Path(os.path.realpath(str(target)))


def _valid_name(name: str) -> str:
    value = str(name or "").strip()
    if not NAME_RE.match(value) or "--" in value:
        raise ValueError("skill name must be 1-64 lowercase alphanumeric/hyphen characters, not starting/ending/doubling hyphens")
    return value


def _safe_rel(file: str) -> str:
    value = str(file or "")
    if not value or len(value) > MAX_PATH_LEN:
        raise ValueError("invalid path: empty or too long")
    if any(ord(ch) < 0x20 or ch == "\x7f" for ch in value):
        raise ValueError("invalid path: control character")
    if any(ch in _BLOCKED for ch in value):
        raise ValueError("invalid path: illegal character")
    if ".." in value:
        raise ValueError("invalid path: '..' not allowed")
    if value.startswith("/") or "//" in value:
        raise ValueError("invalid path: must be relative with no empty segments")
    clean = Path(value).as_posix()
    while clean.startswith("./"):
        clean = clean[2:]
    if clean in ("", ".") or clean.startswith("../") or clean.startswith("/"):
        raise ValueError("invalid path")
    return clean


def _skill_dir(name: str, root: Path | str | None = None) -> Path:
    valid = _valid_name(name)
    base = _root(root)
    allowed = os.path.realpath(str(base))
    # codeql[py/path-injection] valid is name-validated and target is confined under base
    target = os.path.realpath(os.path.join(allowed, valid))
    if not target.startswith(allowed + os.sep):
        raise ValueError("invalid skill path")
    return Path(target)


def _inside(target: Path, base: Path) -> bool:
    allowed = os.path.realpath(str(base))
    candidate = os.path.realpath(str(target))
    return candidate == allowed or candidate.startswith(allowed + os.sep)


def _no_symlink(base: Path, target: Path) -> None:
    current = base
    for part in target.relative_to(base).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("symlink path is not allowed")


def _parse_skill_md(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = -1
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end < 0:
        raise ValueError("SKILL.md frontmatter is not closed")
    front = "".join(lines[1:end])
    body = "".join(lines[end + 1 :])
    try:
        parsed = yaml.safe_load(front) if front.strip() else {}
    except yaml.YAMLError:
        parsed = {}
        for line in front.splitlines():
            if ":" not in line or line.startswith((" ", "\t", "-")):
                continue
            key, value = line.split(":", 1)
            key = key.strip()
            if key:
                parsed[key] = value.strip().strip("'\"")
    if not isinstance(parsed, dict):
        raise ValueError("SKILL.md frontmatter is not a mapping")
    return parsed, body


def _render_skill_md(meta: dict[str, Any], body: str) -> str:
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip()
    return f"---\n{front}\n---\n{body}"


def _read_meta(path: Path) -> dict[str, Any]:
    # codeql[py/path-injection] path is confined by _root/_skill_dir under the skills root
    skill_md = path / "SKILL.md"
    if not skill_md.is_file():
        return {}
    try:
        # codeql[py/path-injection] skill_md stays inside the validated skill directory
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        meta, _body = _parse_skill_md(text)
        return meta
    except Exception:
        return {}


def _walk_files(path: Path) -> list[str]:
    rows: list[str] = []
    try:
        # codeql[py/path-injection] path is confined by _root/_skill_dir under the skills root
        for item in sorted(path.rglob("*")):
            if item.is_symlink():
                continue
            rel = item.relative_to(path).as_posix()
            rows.append(rel + "/" if item.is_dir() else rel)
    except OSError:
        return []
    return rows


def _usage_by_skill() -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    try:
        from modules.loop import skill_usage

        for row in skill_usage.rows(2000):
            name = str(row.get("skill", "") or "")
            if not name:
                continue
            entry = stats.setdefault(name, {"calls": 0, "tasks": set(), "agents": set(), "last_used": 0.0})
            if int(row.get("found", 0) or 0):
                entry["calls"] += 1
                if row.get("task_id"):
                    entry["tasks"].add(str(row.get("task_id")))
                if row.get("agent"):
                    entry["agents"].add(str(row.get("agent")))
                entry["last_used"] = max(entry["last_used"], float(row.get("ts", 0.0) or 0.0))
    except Exception:
        return {}
    return {
        name: {
            "calls": entry["calls"],
            "tasks": len(entry["tasks"]),
            "agents": sorted(entry["agents"]),
            "last_used": entry["last_used"] or None,
        }
        for name, entry in stats.items()
    }


def list_skills(root: Path | str | None = None) -> dict[str, Any]:
    """Return skill directories with metadata, files and usage counters."""
    base = _root(root)
    usage = _usage_by_skill()
    rows: list[dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir(), key=lambda item: item.name)
    except OSError:
        entries = []
    for item in entries:
        # codeql[py/path-injection] item comes from the canonicalised skills root iterdir
        if not item.is_dir() or item.name.startswith(".") or item.name == "__pycache__":
            continue
        meta = _read_meta(item)
        stat = usage.get(item.name, {})
        rows.append(
            {
                "name": item.name,
                "description": str(meta.get("description", "") or ""),
                "license": str(meta.get("license", "") or ""),
                "compatibility": str(meta.get("compatibility", "") or ""),
                "mcps": meta.get("mcps") or [],
                "files": _walk_files(item),
                # codeql[py/path-injection] item comes from the canonicalised skills root iterdir
                "has_skill_md": (item / "SKILL.md").is_file(),
                "calls": int(stat.get("calls", 0) or 0),
                "tasks": int(stat.get("tasks", 0) or 0),
                "usage_agents": list(stat.get("agents", []) or []),
                "last_used": stat.get("last_used"),
            }
        )
    return {"skills": rows, "total": len(rows)}


def create_skill(body: dict[str, Any], root: Path | str | None = None) -> dict[str, Any]:
    """Create a new skill folder with a spec-compliant SKILL.md."""
    data = dict(body or {})
    name = _valid_name(str(data.get("name") or ""))
    description = str(data.get("description") or "").strip()
    if not description:
        raise ValueError("description is required")
    # codeql[py/path-injection] _skill_dir validates name and confines target under the skills root
    target = _skill_dir(name, root)
    # codeql[py/path-injection] _skill_dir validates name and confines target under the skills root
    if target.exists():
        raise ValueError("skill already exists")
    meta: dict[str, Any] = {"name": name, "description": description}
    if str(data.get("license") or "").strip():
        meta["license"] = str(data["license"]).strip()
    if str(data.get("compatibility") or "").strip():
        meta["compatibility"] = str(data["compatibility"]).strip()
    mcps = _clean_list(data.get("mcps"))
    if mcps:
        meta["mcps"] = mcps
    instructions = str(data.get("instructions") or "").strip()
    body = instructions if instructions else f"## {name}\n\n<!-- Describe step-by-step instructions in Markdown. -->\n\n1. \n2. \n3. \n"
    if body and not body.endswith("\n"):
        body += "\n"
    # codeql[py/path-injection] target is confined by _skill_dir under the skills root
    target.mkdir(parents=True, exist_ok=False)
    try:
        # codeql[py/path-injection] target is confined by _skill_dir under the skills root
        (target / "SKILL.md").write_text(_render_skill_md(meta, body), encoding="utf-8")
    except Exception:
        # codeql[py/path-injection] target is confined by _skill_dir under the skills root
        shutil.rmtree(target, ignore_errors=True)
        raise
    return {"name": name, "path": str(target)}


def _clean_list(value: Any) -> list[str]:
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    elif isinstance(value, list):
        items = [str(part).strip() for part in value]
    else:
        items = []
    return [item for item in items if item][:50]


def update_skill_meta(name: str, body: dict[str, Any], root: Path | str | None = None) -> dict[str, Any]:
    """Rewrite safe frontmatter fields while preserving the Markdown body."""
    # codeql[py/path-injection] _skill_dir confines target under the skills root
    target = _skill_dir(name, root)
    # codeql[py/path-injection] target is confined under the skills root
    skill_md = target / "SKILL.md"
    if not skill_md.is_file():
        raise KeyError("skill not found")
    # codeql[py/path-injection] skill_md is confined under the skills root
    current = skill_md.read_text(encoding="utf-8", errors="replace")
    meta, body_text = _parse_skill_md(current)
    if not meta:
        raise ValueError("SKILL.md has no YAML frontmatter")
    data = dict(body or {})
    for key in ("description", "license", "compatibility"):
        if key in data and data[key] is not None:
            meta[key] = str(data[key]).strip()
    if "mcps" in data and data["mcps"] is not None:
        mcps = _clean_list(data["mcps"])
        if mcps:
            meta["mcps"] = mcps
        else:
            meta.pop("mcps", None)
    _atomic_write(skill_md, _render_skill_md(meta, body_text))
    return {"ok": True, "name": _valid_name(name), "meta": meta}


def delete_skill(name: str, root: Path | str | None = None) -> dict[str, Any]:
    """Delete one skill directory that carries a SKILL.md marker."""
    # codeql[py/path-injection] _skill_dir confines target under the skills root
    target = _skill_dir(name, root)
    if not target.exists():
        raise KeyError("skill not found")
    # codeql[py/path-injection] target is confined under the skills root
    if not (target / "SKILL.md").is_file():
        raise ValueError("refusing to delete a directory without SKILL.md")
    # codeql[py/path-injection] target is confined under the skills root
    shutil.rmtree(target)
    return {"deleted": _valid_name(name)}


def list_files(name: str, root: Path | str | None = None) -> dict[str, Any]:
    """List relative files and directories under one skill."""
    # codeql[py/path-injection] _skill_dir confines target under the skills root
    target = _skill_dir(name, root)
    if not target.exists():
        raise KeyError("skill not found")
    return {"files": _walk_files(target)}


def _file_path(name: str, file: str, root: Path | str | None = None) -> tuple[Path, Path, str]:
    # codeql[py/path-injection] _skill_dir confines base under the skills root
    base = _skill_dir(name, root)
    if not base.exists():
        raise KeyError("skill not found")
    rel = _safe_rel(file)
    # codeql[py/path-injection] rel rejects traversal and _no_symlink/_inside confine target under base
    target = base / rel
    _no_symlink(base, target)
    if not _inside(target, base):
        raise ValueError("invalid path")
    return base, target, rel


def read_file(name: str, file: str, root: Path | str | None = None) -> dict[str, Any]:
    """Read one bounded UTF-8 skill file."""
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    _base, target, rel = _file_path(name, file, root)
    if not target.exists():
        raise KeyError("file not found")
    if target.is_dir():
        raise ValueError("path is a directory")
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    if target.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("file exceeds size cap")
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    return {"file": rel, "content": target.read_text(encoding="utf-8", errors="replace")}


def _atomic_write(path: Path, text: str) -> None:
    # codeql[py/path-injection] path is confined by _file_path/_skill_dir under the skills root
    path.parent.mkdir(parents=True, exist_ok=True)
    # codeql[py/path-injection] tmp is created inside the confined parent directory
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        # codeql[py/path-injection] tmp is created by mkstemp inside the confined parent
        os.chmod(tmp, 0o644)
        # codeql[py/path-injection] tmp and path are confined siblings in the skills tree
        os.replace(tmp, path)
    finally:
        # codeql[py/path-injection] tmp is created by mkstemp inside the confined parent
        if os.path.exists(tmp):
            try:
                # codeql[py/path-injection] tmp is created by mkstemp inside the confined parent
                os.unlink(tmp)
            except OSError:
                pass


def write_file(name: str, file: str, content: str, root: Path | str | None = None) -> dict[str, Any]:
    """Write one bounded skill file atomically."""
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    _base, target, rel = _file_path(name, file, root)
    text = str(content or "")
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError("file exceeds size cap")
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    if target.exists() and target.is_dir():
        raise ValueError("path is a directory")
    _atomic_write(target, text)
    return {"ok": True, "file": rel, "bytes": len(text.encode("utf-8"))}


def create_dir(name: str, path: str, root: Path | str | None = None) -> dict[str, Any]:
    """Create one directory inside a skill."""
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    _base, target, rel = _file_path(name, path, root)
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    target.mkdir(parents=True, exist_ok=True)
    return {"dir": rel}


def delete_path(name: str, file: str, root: Path | str | None = None) -> dict[str, Any]:
    """Delete one file or directory inside a skill."""
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    base, target, rel = _file_path(name, file, root)
    if not target.exists():
        raise KeyError("not found")
    # codeql[py/path-injection] _file_path confines target under the validated skill directory
    if target.resolve() == base.resolve():
        raise ValueError("cannot delete skill root")
    if target.is_dir():
        # codeql[py/path-injection] _file_path confines target under the validated skill directory
        shutil.rmtree(target)
    else:
        # codeql[py/path-injection] _file_path confines target under the validated skill directory
        target.unlink()
    return {"deleted": rel}


def _safe_upload_name(payload: bytes, requested: str = "") -> str:
    if requested:
        return _valid_name(requested)
    import io
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for info in archive.infolist():
                if Path(info.filename).name == "SKILL.md":
                    text = archive.read(info).decode("utf-8", errors="replace")
                    meta, _ = _parse_skill_md(text)
                    candidate = str(meta.get("name") or "").strip()
                    if candidate:
                        return _valid_name(candidate)
                    parts = Path(info.filename).parts
                    if len(parts) > 1:
                        return _valid_name(parts[0])
    except Exception:
        pass
    raise ValueError("skill archive must declare a valid skill name")


def upload_skill(payload: bytes, *, name: str = "", overwrite: bool = False, root: Path | str | None = None) -> dict[str, Any]:
    """Validate and install uploaded skill zip using the shared safe importer."""
    from modules.loop import skill_upload

    inferred = _safe_upload_name(payload, name)
    base = _root(root)
    result = skill_upload.import_zip(
        payload,
        skills_dir=base,
        name=inferred,
        overwrite=overwrite,
        conflict="overwrite" if overwrite else "error",
    )
    return result


def usage_detail(name: str, limit: int = 100) -> dict[str, Any]:
    """Return recent usage rows for one skill."""
    _valid_name(name)
    from modules.loop import observability

    data = observability.skill_usage_detail(name)
    data["rows"] = list(data.get("rows", []))[: max(1, int(limit or 100))]
    return data


__all__ = [
    "MAX_FILE_BYTES",
    "MAX_PATH_LEN",
    "NAME_RE",
    "create_dir",
    "create_skill",
    "delete_path",
    "delete_skill",
    "list_files",
    "list_skills",
    "read_file",
    "update_skill_meta",
    "upload_skill",
    "usage_detail",
    "write_file",
]
