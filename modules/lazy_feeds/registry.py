"""Feed catalogue loading from the lazyaddon directories.

Scans every configured addon directory for ``*.yaml`` files carrying a
``feed`` block and returns one :class:`~modules.lazy_feeds.spec.FeedSpec`
per feed. Fail-soft like the addon and PoC catalogues: an unreadable or
oversized file degrades to a warning and the remaining feeds still load.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

from modules.lazy_feeds.spec import FeedSpec, FeedSpecError, parse_feed

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

log = logging.getLogger("lazy_feeds.registry")

MAX_YAML_BYTES = 200_000
CACHE_TTL_SEC = 2.0

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"at": 0.0, "key": None, "feeds": None}


def _addon_dirs() -> list[Path]:
    """Return the configured addon directories, primary first."""
    try:
        from modules import external_assets

        return [Path(item) for item in external_assets.addon_dirs()]
    except Exception:
        return [Path(__file__).resolve().parent.parent.parent / "lazyaddons"]


def _cache_key(dirs: list[Path]) -> tuple:
    """Return a change-detection key over the YAML files of ``dirs``."""
    rows: list[tuple[str, int, int]] = []
    for directory in dirs:
        try:
            for path in sorted(directory.glob("*.yaml")):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                rows.append((str(path), int(stat.st_mtime), int(stat.st_size)))
        except OSError:
            continue
    return tuple(rows)


def _read_feed(path: Path, seen: set[str]) -> FeedSpec | None:
    """Parse one YAML file into a feed spec.

    Args:
        path: Candidate YAML file.
        seen: Feed names already loaded (primary directories win).

    Returns:
        The spec, or None when the file is not a feed or is a duplicate.
    """
    try:
        if path.stat().st_size > MAX_YAML_BYTES:
            log.warning("feed YAML too large, skipped: %s", path)
            return None
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if yaml else None
    except (OSError, ValueError) as exc:
        log.warning("unreadable feed YAML %s: %s", path, exc)
        return None
    if not isinstance(data, dict) or "feed" not in data:
        return None
    try:
        spec = parse_feed(data, source=str(path), addon_name=str(data.get("name") or path.stem))
    except FeedSpecError as exc:
        log.warning("invalid feed YAML %s: %s", path, exc)
        return None
    if spec is None or spec.name in seen:
        return None
    return spec


def load_all(force: bool = False) -> dict[str, FeedSpec]:
    """Return every declared feed keyed by name.

    Args:
        force: Bypass the short-lived in-process cache.

    Returns:
        Ordered mapping name -> spec.
    """
    dirs = _addon_dirs()
    key = _cache_key(dirs)
    with _LOCK:
        if not force and _CACHE["feeds"] is not None and _CACHE["key"] == key and (time.time() - _CACHE["at"]) < CACHE_TTL_SEC:
            return dict(_CACHE["feeds"])
        feeds: dict[str, FeedSpec] = {}
        seen: set[str] = set()
        for directory in dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.yaml")):
                spec = _read_feed(path, seen)
                if spec is not None:
                    seen.add(spec.name)
                    feeds[spec.name] = spec
        _CACHE.update({"at": time.time(), "key": key, "feeds": feeds})
        return dict(feeds)


def get(name: str, force: bool = False) -> FeedSpec | None:
    """Return one feed by name, or None when it is not declared.

    Args:
        name: Feed name (``kev``, ``cve_kev`` is normalized).
        force: Bypass the short-lived in-process cache.

    Returns:
        The spec or None.
    """
    token = str(name or "").strip().lower()
    if token.startswith("cve_"):
        token = token[4:]
    return load_all(force=force).get(token)


def names(only_enabled: bool = False) -> list[str]:
    """Return declared feed names in catalogue order.

    Args:
        only_enabled: Restrict to feeds enabled for a default sync.

    Returns:
        Feed names.
    """
    feeds = load_all()
    return [name for name, spec in feeds.items() if spec.enabled or not only_enabled]


__all__ = ["MAX_YAML_BYTES", "get", "load_all", "names"]
