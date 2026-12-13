"""YAML-driven artefact provisioning for lab and gym scenarios.

Every lab that needs files the repository does not ship (VirtualBox disks,
ISOs, provisioning scripts, exported archives) declares its sources in
``config/lab_artifacts.yaml`` (or under the payload ``lab_artifacts`` key).
This module is the single downloader/extractor used by ``lab start``,
``gym start`` and :mod:`modules.ad_training_lab`; Docker and WinBox labs
provision themselves through their own backends.

Security invariants:

1. Only ``https`` URLs are fetched by default; the shared URL validator
   rejects shell metacharacters before any network I/O.
2. Downloads are capped by a per-artefact byte limit and written to a
   temporary file, then moved into place atomically.
3. SHA-256 digests are verified when declared; unverified downloads are
   reported as such in the result rows.
4. Archive extraction refuses absolute paths, ``..`` traversal, links and
   special members.
5. A failed artefact never raises out of ``provision``; it returns a row
   with ``ok`` false and a human-readable ``error``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - PyYAML is a hard dependency
    yaml = None  # type: ignore

from core.errors import SecurityViolation
from core.paths import realpath_within_base
from core.safe_exec import safe_git_clone, validate_url

log = logging.getLogger("lab_artifacts")

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE_DIR / "config" / "lab_artifacts.yaml"
PAYLOAD_KEY = "lab_artifacts"
SESSIONS_SUBDIR = "lab_artifacts"

DEFAULT_TIMEOUT_SEC = 300.0
DEFAULT_MAX_BYTES = 4 * 1024**3
CHUNK_BYTES = 1024 * 1024
HTTP_CONNECT_TIMEOUT_SEC = 30.0
MAX_REDIRECTS = 5
EXTRACT_CAP_MULTIPLIER = 4

ALLOWED_SCHEMES = frozenset({"https"})
SOURCE_KINDS = frozenset({"http", "git"})
EXTRACT_KINDS = frozenset({"none", "auto", "zip", "tar", "gz"})

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_ARCHIVE_SUFFIXES = (
    (".tar.gz", "tar"),
    (".tgz", "tar"),
    (".tar", "tar"),
    (".zip", "zip"),
    (".gz", "gz"),
)

Notify = Callable[[str], None]
Fetcher = Callable[..., None]


def _yaml_module() -> Any:
    """Return PyYAML or raise a clear runtime error."""
    if yaml is None:  # pragma: no cover
        raise RuntimeError("PyYAML is required for lab artefact provisioning")
    return yaml


def _payload() -> Mapping[str, Any]:
    """Load ``payload.json`` defensively."""
    try:
        from core.config import load_payload

        return dict(load_payload() or {})
    except Exception:  # pragma: no cover - config errors never block listing
        return {}


def _read_yaml(path: Path) -> dict[str, Any]:
    """Read one YAML mapping, returning an empty mapping on failure."""
    target = Path(path)
    if not target.is_file():
        return {}
    try:
        data = _yaml_module().safe_load(target.read_text(encoding="utf-8"))
    except Exception as exc:  # pragma: no cover - malformed operator config
        log.warning("lab_artifacts config unreadable at %s: %s", target, exc)
        return {}
    return dict(data) if isinstance(data, dict) else {}


def _normalize_item(raw: Any, index: int) -> dict[str, Any] | None:
    """Validate and normalize one artefact declaration.

    Args:
        raw: Declared artefact mapping.
        index: Declaration position, used for a fallback name.

    Returns:
        The normalized mapping, or ``None`` when the declaration is not a
        mapping.
    """
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name", "") or f"artifact{index}")
    source = str(raw.get("source", "") or "http").strip().lower()
    extract = str(raw.get("extract", "") or "auto").strip().lower()
    max_bytes = raw.get("max_bytes", DEFAULT_MAX_BYTES)
    try:
        max_bytes = int(max_bytes)
    except (TypeError, ValueError):
        max_bytes = DEFAULT_MAX_BYTES
    if max_bytes <= 0:
        max_bytes = DEFAULT_MAX_BYTES
    try:
        max_extract_bytes = int(raw.get("max_extract_bytes", 0) or 0)
    except (TypeError, ValueError):
        max_extract_bytes = 0
    return {
        "name": name,
        "source": source if source in SOURCE_KINDS else "http",
        "url": str(raw.get("url", "") or "").strip(),
        "dest": str(raw.get("dest", "") or "").strip(),
        "sha256": str(raw.get("sha256", "") or "").strip().lower(),
        "extract": extract if extract in EXTRACT_KINDS else "auto",
        "optional": bool(raw.get("optional", False)),
        "max_bytes": max_bytes,
        "max_extract_bytes": max(0, max_extract_bytes),
        "timeout": float(raw.get("timeout", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC),
    }


def load_specs(
    path: Path | str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Load and merge artefact specifications.

    Precedence: ``config/lab_artifacts.yaml`` supplies the baseline and the
    payload ``lab_artifacts`` mapping overrides or adds scenarios.

    Args:
        path: Optional YAML path override (tests).
        payload: Optional payload mapping override (tests).

    Returns:
        Mapping of scenario key to ``{"root": str, "artifacts": [...]}``.
    """
    document = _read_yaml(Path(path) if path is not None else CONFIG_FILE)
    specs: dict[str, dict[str, Any]] = {}
    for scenario, raw in (document.get("scenarios") or {}).items():
        if not isinstance(raw, dict):
            continue
        items = [
            item
            for position, entry in enumerate(raw.get("artifacts") or [])
            if (item := _normalize_item(entry, position)) is not None
        ]
        specs[str(scenario)] = {"root": str(raw.get("root", "") or ""), "artifacts": items}
    data = dict(payload) if payload is not None else _payload()
    overrides = data.get(PAYLOAD_KEY) or {}
    if isinstance(overrides, Mapping):
        for scenario, raw in overrides.items():
            if isinstance(raw, list):
                root, entries = "", raw
            elif isinstance(raw, Mapping):
                root, entries = str(raw.get("root", "") or ""), raw.get("artifacts") or []
            else:
                continue
            items = [
                item
                for position, entry in enumerate(entries)
                if (item := _normalize_item(entry, position)) is not None
            ]
            specs[str(scenario)] = {"root": root, "artifacts": items}
    return specs


def scenario_names(
    path: Path | str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return every scenario with declared artefacts."""
    return sorted(load_specs(path, payload))


def has_spec(
    scenario: str,
    path: Path | str | None = None,
    payload: Mapping[str, Any] | None = None,
) -> bool:
    """Return whether a scenario declares any artefact."""
    spec = load_specs(path, payload).get(str(scenario or ""))
    return bool(spec and spec.get("artifacts"))


def root_for(
    scenario: str,
    specs: Mapping[str, dict[str, Any]] | None = None,
) -> Path:
    """Resolve the installation root for one scenario.

    An explicit ``root`` in the specification wins; the AD training lab
    reuses :func:`modules.ad_training_lab.root` (payload
    ``AD_LAB_INSTALL_PATH``); every other scenario lives under
    ``sessions/lab_artifacts/<scenario>``.

    Args:
        scenario: Scenario key.
        specs: Optional pre-loaded specifications.

    Returns:
        Absolute installation root, not created.
    """
    spec = (specs or load_specs()).get(scenario) or {}
    configured = str(spec.get("root", "") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        return candidate if candidate.is_absolute() else (BASE_DIR / candidate)
    if scenario == "ad-training-lab":
        try:
            from modules import ad_training_lab

            return ad_training_lab.root()
        except Exception:  # pragma: no cover - defensive
            return BASE_DIR / "sessions" / "ad-training-lab"
    return BASE_DIR / "sessions" / SESSIONS_SUBDIR / scenario


def _sha256(path: Path) -> str:
    """Return the lowercase SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def _resolve_dest(root: Path, dest: str) -> Path:
    """Resolve a relative destination, refusing escapes from the root.

    Args:
        root: Installation root.
        dest: Relative destination path.

    Returns:
        The confined absolute destination.

    Raises:
        ValueError: The destination is empty or escapes the root.
    """
    clean = dest.strip().replace("\\", "/")
    if not clean or clean.startswith("/") or _DRIVE_RE.match(clean):
        raise ValueError(f"invalid artefact destination: {dest!r}")
    try:
        return Path(realpath_within_base(str(root), clean))
    except SecurityViolation as exc:
        raise ValueError(f"artefact destination escapes {root}: {dest!r}") from exc


def _archive_kind(item: Mapping[str, Any]) -> str:
    """Return ``zip``, ``tar``, ``gz`` or ``none`` for one artefact."""
    declared = str(item.get("extract", "auto") or "auto").lower()
    if declared in ("zip", "tar", "gz"):
        return declared
    if declared == "none":
        return "none"
    haystack = f"{item.get('url', '')}|{item.get('dest', '')}".lower()
    for suffix, kind in _ARCHIVE_SUFFIXES:
        if haystack.endswith(suffix) or f"{suffix}|" in haystack:
            return kind
    return "none"


def _safe_member_path(target_dir: Path, name: str) -> Path:
    """Resolve one archive member, refusing traversal.

    Args:
        target_dir: Extraction directory.
        name: Member name from the archive.

    Returns:
        The confined absolute member path.

    Raises:
        ValueError: The member path is absolute or escapes the directory.
    """
    clean = name.replace("\\", "/")
    if not clean or clean.startswith("/") or _DRIVE_RE.match(clean):
        raise ValueError(f"archive member escapes: {name!r}")
    try:
        return Path(realpath_within_base(str(target_dir), clean))
    except SecurityViolation as exc:
        raise ValueError(f"archive member escapes: {name!r}") from exc


def _extract_zip(archive: Path, target_dir: Path, notify: Notify | None = None, limit: int = 0) -> None:
    """Extract a zip archive with traversal and expansion protection."""
    total = 0
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            member = _safe_member_path(target_dir, info.filename)
            if info.is_dir():
                member.mkdir(parents=True, exist_ok=True)
                continue
            if limit and total + max(0, info.file_size) > limit:
                raise RuntimeError(f"archive expands past {limit} bytes")
            member.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, member.open("wb") as sink:
                for block in iter(lambda: source.read(CHUNK_BYTES), b""):
                    total += len(block)
                    if limit and total > limit:
                        raise RuntimeError(f"archive expands past {limit} bytes")
                    sink.write(block)
            if notify:
                notify(f"extracted {info.filename}")


def _extract_tar(archive: Path, target_dir: Path, notify: Notify | None = None, limit: int = 0) -> None:
    """Extract a tar archive, refusing links and capping expansion."""
    total = 0
    with tarfile.open(archive, "r:*") as bundle:
        for info in bundle.getmembers():
            member = _safe_member_path(target_dir, info.name)
            if info.isdir():
                member.mkdir(parents=True, exist_ok=True)
                continue
            if not info.isfile():
                raise ValueError(f"archive member not a regular file: {info.name!r}")
            if limit and total + max(0, info.size) > limit:
                raise RuntimeError(f"archive expands past {limit} bytes")
            member.parent.mkdir(parents=True, exist_ok=True)
            source = bundle.extractfile(info)
            if source is None:
                continue
            with source, member.open("wb") as sink:
                block = source.read(CHUNK_BYTES)
                while block:
                    total += len(block)
                    if limit and total > limit:
                        raise RuntimeError(f"archive expands past {limit} bytes")
                    sink.write(block)
                    block = source.read(CHUNK_BYTES)
            if notify:
                notify(f"extracted {info.name}")


def _extract_gz(archive: Path, target_dir: Path, notify: Notify | None = None, limit: int = 0) -> None:
    """Decompress a single gzip stream into the target directory."""
    name = archive.name[:-3] if archive.name.lower().endswith(".gz") else f"{archive.name}.out"
    member = _safe_member_path(target_dir, name)
    member.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with archive.open("rb") as source, member.open("wb") as sink:
        for block in iter(lambda: source.read(CHUNK_BYTES), b""):
            total += len(block)
            if limit and total > limit:
                raise RuntimeError(f"archive expands past {limit} bytes")
            sink.write(block)
    if notify:
        notify(f"extracted {name}")


def _extract_archive(
    archive: Path,
    target_dir: Path,
    kind: str,
    notify: Notify | None = None,
    limit: int = 0,
) -> None:
    """Extract one archive into ``target_dir`` by kind."""
    target_dir.mkdir(parents=True, exist_ok=True)
    if kind == "zip":
        _extract_zip(archive, target_dir, notify, limit)
    elif kind == "tar":
        _extract_tar(archive, target_dir, notify, limit)
    elif kind == "gz":
        _extract_gz(archive, target_dir, notify, limit)


def _http_fetch(
    url: str,
    target: Path,
    *,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    max_bytes: int = DEFAULT_MAX_BYTES,
    notify: Notify | None = None,
) -> None:
    """Download one HTTPS URL to ``target`` with a hard byte cap.

    Redirects are followed manually so every hop is re-validated as HTTPS;
    a ``https`` → ``http`` downgrade is refused before the body is read.

    Args:
        url: HTTPS URL.
        target: Destination file path (written in place).
        timeout: Read timeout in seconds.
        max_bytes: Maximum accepted payload size.
        notify: Optional progress callback.

    Raises:
        ValueError: The URL is invalid or uses a disallowed scheme.
        RuntimeError: The download exceeds ``max_bytes`` or redirects
            past :data:`MAX_REDIRECTS`.
        requests.RequestException: Network or HTTP failure.
    """
    from urllib.parse import urljoin

    import requests

    current = validate_url(url)
    written = 0
    with requests.Session() as session:
        for _hop in range(MAX_REDIRECTS + 1):
            scheme = current.split(":", 1)[0].lower()
            if scheme not in ALLOWED_SCHEMES:
                raise ValueError(f"refusing non-https artefact URL: {current[:80]}")
            with session.get(
                current,
                stream=True,
                timeout=(HTTP_CONNECT_TIMEOUT_SEC, timeout),
                allow_redirects=False,
            ) as response:
                if response.is_redirect or response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location", "")
                    if not location:
                        raise RuntimeError(f"redirect without Location from {current[:80]}")
                    current = validate_url(urljoin(current, location))
                    continue
                response.raise_for_status()
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise RuntimeError(f"artefact exceeds {max_bytes} bytes: {current[:80]}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("wb") as sink:
                    for block in response.iter_content(CHUNK_BYTES):
                        if not block:
                            continue
                        written += len(block)
                        if written > max_bytes:
                            raise RuntimeError(f"artefact exceeds {max_bytes} bytes: {current[:80]}")
                        sink.write(block)
                if notify:
                    notify(f"downloaded {written} bytes from {current.split('/')[-1]}")
                return
    raise RuntimeError(f"too many redirects fetching {url[:80]}")


def _target_state(target: Path, sha256: str) -> str:
    """Classify an existing target as ``missing``, ``match`` or ``mismatch``."""
    if not target.is_file():
        return "missing"
    if not sha256:
        return "match"
    try:
        return "match" if _sha256(target) == sha256 else "mismatch"
    except OSError:
        return "mismatch"


def _provision_http(
    item: Mapping[str, Any],
    root: Path,
    fetcher: Fetcher,
    notify: Notify | None,
) -> dict[str, Any]:
    """Provision one http(s) artefact, returning a result row."""
    name = str(item["name"])
    url = str(item["url"])
    if not url:
        return {
            "name": name,
            "ok": False,
            "status": "unconfigured",
            "error": f"{name}: url not configured in config/lab_artifacts.yaml",
        }
    if not item.get("dest"):
        return {"name": name, "ok": False, "status": "invalid", "error": f"{name}: dest is required"}
    dest = _resolve_dest(root, str(item["dest"]))
    kind = _archive_kind(item)
    sha256 = str(item.get("sha256", "") or "")
    if sha256 and not _SHA256_RE.match(sha256):
        return {"name": name, "ok": False, "status": "invalid", "error": f"{name}: malformed sha256"}
    if kind != "none":
        if dest.is_dir() and any(dest.iterdir()):
            return {
                "name": name,
                "ok": True,
                "status": "skipped",
                "path": str(dest),
                "verified": bool(sha256),
            }
        state = "missing"
    else:
        state = _target_state(dest, sha256)
        if state == "match":
            return {
                "name": name,
                "ok": True,
                "status": "skipped",
                "path": str(dest),
                "verified": bool(sha256),
            }
    dest.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=str(dest.parent))
    os.close(handle)
    staging = Path(temporary)
    max_bytes = int(item.get("max_bytes", DEFAULT_MAX_BYTES))
    extract_limit = int(item.get("max_extract_bytes", 0) or 0) or (max_bytes * EXTRACT_CAP_MULTIPLIER)
    try:
        if notify:
            notify(f"fetching {name} from {url.split('/')[-1]}")
        fetcher(
            url,
            staging,
            timeout=float(item.get("timeout", DEFAULT_TIMEOUT_SEC)),
            max_bytes=max_bytes,
            notify=notify,
        )
        verified = False
        if sha256:
            if _sha256(staging) != sha256:
                return {"name": name, "ok": False, "status": "checksum", "error": f"{name}: sha256 mismatch"}
            verified = True
        if kind != "none":
            _extract_archive(staging, dest, kind, notify, extract_limit)
            return {
                "name": name,
                "ok": True,
                "status": "extracted",
                "path": str(dest),
                "verified": verified,
            }
        os.replace(staging, dest)
        return {
            "name": name,
            "ok": True,
            "status": "downloaded",
            "path": str(dest),
            "verified": verified,
        }
    finally:
        if staging.exists():
            staging.unlink(missing_ok=True)


def _provision_git(
    item: Mapping[str, Any],
    root: Path,
    notify: Notify | None,
) -> dict[str, Any]:
    """Clone one git source into ``root/dest``, returning a result row."""
    name = str(item["name"])
    url = str(item["url"])
    if not url:
        return {
            "name": name,
            "ok": False,
            "status": "unconfigured",
            "error": f"{name}: url not configured in config/lab_artifacts.yaml",
        }
    if not item.get("dest"):
        return {"name": name, "ok": False, "status": "invalid", "error": f"{name}: dest is required"}
    dest = _resolve_dest(root, str(item["dest"]))
    if dest.is_dir() and any(dest.iterdir()):
        return {"name": name, "ok": True, "status": "skipped", "path": str(dest), "verified": False}
    dest.parent.mkdir(parents=True, exist_ok=True)
    if notify:
        notify(f"cloning {name} from {url}")
    result = safe_git_clone(url, dest, timeout=float(item.get("timeout", DEFAULT_TIMEOUT_SEC)))
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-300:]
        return {"name": name, "ok": False, "status": "clone", "error": f"{name}: git clone failed: {detail}"}
    return {"name": name, "ok": True, "status": "cloned", "path": str(dest), "verified": False}


def _provision_one(
    item: Mapping[str, Any],
    root: Path,
    fetcher: Fetcher,
    notify: Notify | None,
) -> dict[str, Any]:
    """Provision one artefact, mapping every failure to a result row."""
    try:
        if str(item.get("source")) == "git":
            return _provision_git(item, root, notify)
        return _provision_http(item, root, fetcher, notify)
    except Exception as exc:
        return {"name": str(item.get("name", "")), "ok": False, "status": "error", "error": str(exc)}


def provision(
    scenario: str,
    *,
    root: Path | str | None = None,
    notify: Notify | None = None,
    fetcher: Fetcher | None = None,
    specs: Mapping[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Provision every declared artefact for one scenario.

    Args:
        scenario: Scenario key.
        root: Optional installation root override.
        notify: Optional progress callback.
        fetcher: Optional downloader override (tests).
        specs: Optional pre-loaded specifications.

    Returns:
        Mapping with ``success``, ``scenario``, ``root``, ``skipped``,
        ``artifacts`` (per-file rows) and ``error``.
    """
    loaded = dict(specs) if specs is not None else load_specs()
    key = str(scenario or "")
    spec = loaded.get(key)
    if not spec or not spec.get("artifacts"):
        return {
            "success": True,
            "scenario": key,
            "root": "",
            "skipped": True,
            "reason": "no artifacts configured",
            "artifacts": [],
            "error": "",
        }
    base = Path(root).expanduser() if root is not None else root_for(key, loaded)
    fetch = fetcher or _http_fetch
    rows: list[dict[str, Any]] = []
    for item in spec["artifacts"]:
        row = _provision_one(item, base, fetch, notify)
        rows.append(row)
    failures = [row for row in rows if not row.get("ok") and not _is_optional(spec, row)]
    error = "; ".join(str(row.get("error", "")) for row in failures) if failures else ""
    return {
        "success": not failures,
        "scenario": key,
        "root": str(base),
        "skipped": False,
        "artifacts": rows,
        "error": error,
    }


def _is_optional(spec: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """Return whether a failed row belongs to an optional artefact."""
    name = row.get("name")
    for item in spec.get("artifacts", []):
        if item.get("name") == name:
            return bool(item.get("optional"))
    return False


def summarize(report: Mapping[str, Any]) -> str:
    """Render a one-line summary of a provisioning report.

    Args:
        report: Value returned by :func:`provision`.

    Returns:
        A short status line suitable for CLI output.
    """
    if report.get("skipped"):
        return str(report.get("reason", "no artifacts configured"))
    rows = report.get("artifacts") or []
    failures = [row for row in rows if not row.get("ok") and str(row.get("status")) != "unconfigured"]
    if failures:
        return f"{len(failures)} artefact(s) failed: {report.get('error', '')[:200]}"
    optional = [row for row in rows if not row.get("ok") and str(row.get("status")) == "unconfigured"]
    if optional:
        ready = len(rows) - len(optional)
        return f"{ready} artefact(s) ready; {len(optional)} optional unconfigured under {report.get('root', '')}"
    return f"{len(rows)} artefact(s) ready under {report.get('root', '')}"


__all__ = [
    "BASE_DIR",
    "CONFIG_FILE",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_TIMEOUT_SEC",
    "PAYLOAD_KEY",
    "has_spec",
    "load_specs",
    "provision",
    "root_for",
    "scenario_names",
    "summarize",
]
