"""Operator-owned YAML catalog of every routable shell verb.

The autonomous loop historically routed only the built-in ``auto_*``
verbs; every other cmd2 command was reachable only when the text of an
intent literally named it. This module flips the model: the shell
catalogue is discovered once (``cli/command_index.json`` plus the same
``do_*`` scan the CLI bridge uses), materialised as ``config/verbs.yaml``
and every entry starts disabled unless it is enabled today.

Ownership split (SOLID):

- this module owns discovery, YAML persistence and catalog queries;
- ``modules/orchestrator_config`` keeps owning the merged view the loop
  reads, so the TUI, the API and the planner see one truth;
- operator toggles live in ``config/verbs.yaml`` (versioned, diffable),
  payload overrides keep working for advanced verb fields.

A missing, invalid or oversized YAML never raises into the loop: the
catalog degrades to "no catalog entries" and routing falls back to the
built-in verb set only.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

import logging

log = logging.getLogger("verb_catalog")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = REPO_ROOT / "config" / "verbs.yaml"
DEFAULT_INDEX_PATH = REPO_ROOT / "cli" / "command_index.json"

BUILTIN_ENABLED_VERBS: frozenset[str] = frozenset({"lazynmap"})

ADDON_VERB_PREFIX = "addon:"
POC_VERB_PREFIX = "poc:"

ADDON_PHASE_MAP: dict[str, str] = {
    "01": "recon",
    "02": "enum",
    "03": "exploit",
    "04": "exploit",
    "05": "exploit",
    "06": "privesc",
    "07": "lateral",
    "08": "lateral",
    "09": "exfil",
    "10": "exploit",
    "11": "report",
    "12": "exploit",
    "16": "exploit",
    "17": "exploit",
    "18": "exploit",
    "20": "exploit",
}
ADDON_CATEGORY_PHASE_MAP: dict[str, str] = {
    "05. Exploitation": "exploit",
    "05. Lateral Movement": "lateral",
    "07. Credential Access": "cred",
}

_CACHE_TTL_SEC = 2.0
_CACHE_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"at": 0.0, "path": None, "config_key": None, "entries": None}
_ADDON_CACHE: dict[str, Any] = {"key": None, "rows": None}
_INDEX_CACHE: dict[str, Any] = {"key": None, "rows": None}
_LOAD_CACHE: dict[str, Any] = {"key": None, "verbs": None}


def _parse_yaml(source: Any) -> Any:
    """Parse YAML with the fast C loader when available."""
    loader = getattr(yaml, "CSafeLoader", None)
    if loader is not None:
        return yaml.load(source, Loader=loader)
    return yaml.safe_load(source)


def _addon_fingerprint(directories: list[Path]) -> tuple:
    """Return a cheap directory fingerprint for the lazyaddon sweep."""
    fingerprint: list[tuple] = []
    for base in directories:
        try:
            paths = sorted(Path(base).glob("*.yaml"))
        except OSError:
            fingerprint.append((str(base), "unreadable"))
            continue
        rows: list[tuple] = []
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            rows.append((str(path), stat.st_mtime_ns, stat.st_size))
        fingerprint.append((str(base), tuple(rows)))
    return tuple(fingerprint)


@dataclass(frozen=True)
class VerbCatalogConfig:
    """Centralised paths and limits for the catalog subsystem.

    Args:
        catalog_path: YAML file holding the operator catalog.
        index_path: Pre-built command index JSON.
        addons_dir: Directory of lazyaddon YAML manifests; ``None`` keeps
            the sweep off so unit sandboxes stay single-surface tests.
        version: Schema version this module reads and writes.
        default_enabled: Enabled flag for newly discovered commands.
        max_yaml_bytes: Safety cap so a corrupt file cannot stall reads.
        search_limit: Default row cap for :func:`search`.
    """

    catalog_path: Path = field(default=DEFAULT_CATALOG_PATH)
    index_path: Path = field(default=DEFAULT_INDEX_PATH)
    addons_dir: Path | None = None
    poc_catalog_path: Path | None = None
    version: int = 1
    default_enabled: bool = False
    max_yaml_bytes: int = 1_000_000
    search_limit: int = 60
    extra_addons_dirs: tuple[Path, ...] = ()


def _default_config() -> VerbCatalogConfig:
    """Return the process-wide configuration (override point for tests)."""
    try:
        from modules.external_assets import addon_dirs

        directories = addon_dirs()
    except ImportError:
        directories = [REPO_ROOT / "lazyaddons"]
    primary = directories[0] if directories else REPO_ROOT / "lazyaddons"
    poc_path = REPO_ROOT / "config" / "poc_verbs.yaml"
    return VerbCatalogConfig(
        addons_dir=primary if primary.is_dir() else None,
        extra_addons_dirs=tuple(directories[1:]),
        poc_catalog_path=poc_path if poc_path.is_file() else None,
    )


def _builtin_names() -> set[str]:
    """Return the verbs that are enabled today and must stay enabled."""
    names = set(BUILTIN_ENABLED_VERBS)
    try:
        from modules.auto_registry import AUTO_VERBS

        names.update(spec.verb for spec in AUTO_VERBS)
    except Exception:
        pass
    return names


def _phase_fallback(verb: str) -> str:
    """Return the kill-chain phase for a verb absent from the index."""
    try:
        from modules.lazy_cli_bridge import phase_for

        return phase_for(verb)
    except Exception:
        return "other"


def _phases_for(stored: dict[str, Any], phase: str) -> tuple[str, ...]:
    """Return the ordered kill-chain phases a verb is valid in.

    A verb may declare an explicit ``phases`` list to be routable in more
    than one kill-chain phase (for example a chaining verb valid across
    every post-foothold phase). When absent or empty, the single ``phase``
    is the sole member, so legacy single-phase entries behave unchanged.

    Args:
        stored: The verb's stored catalog entry.
        phase: The resolved single phase used as the fallback member.

    Returns:
        A deduplicated tuple of lowercased phase names, always non-empty.
    """
    raw = stored.get("phases")
    out: list[str] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            name = str(item or "").strip().lower()
            if name and name not in out:
                out.append(name)
    if not out:
        fallback = str(phase or "").strip().lower()
        out = [fallback] if fallback else []
    return tuple(out)


def _risk_fallback(verb: str) -> str:
    """Return the risk class for a verb absent from the index."""
    try:
        from modules.lazy_cli_bridge import risk_for

        return risk_for(verb)
    except Exception:
        return "safe"


def _addon_discoveries(config: VerbCatalogConfig) -> dict[str, dict[str, str]]:
    """Return enabled lazyaddons as pseudo-verbs keyed ``addon:<name>``.

    Args:
        config: Active configuration; the sweep runs only when
            ``addons_dir`` is set.

    Returns:
        Mapping of ``addon:<name>`` to ``{summary, phase}`` metadata for
        every enabled lazyaddon; a failing parse or read skips the file
        instead of breaking the catalog.
    """
    directories = list(config.extra_addons_dirs)
    if config.addons_dir is not None:
        directories = [config.addons_dir, *directories]
    if not directories:
        return {}
    key = _addon_fingerprint(directories)
    if _ADDON_CACHE["key"] == key and _ADDON_CACHE["rows"] is not None:
        return {name: dict(meta) for name, meta in _ADDON_CACHE["rows"].items()}
    out: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    for base in directories:
        try:
            paths = sorted(Path(base).glob("*.yaml"))
        except OSError as exc:
            log.warning("lazyaddon dir unreadable at %s: %s", base, exc)
            continue
        for path in paths:
            try:
                data = _parse_yaml(path.read_text(encoding="utf-8", errors="replace")) or {}
            except Exception as exc:
                log.warning("lazyaddon unreadable at %s: %s", path, exc)
                continue
            if not isinstance(data, dict) or not bool(data.get("enabled", True)):
                continue
            name = str(data.get("name", "") or path.stem).strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            category = str(data.get("category", "") or "")
            prefix = re.match(r"\A(\d{2})", category.strip())
            phase = ADDON_CATEGORY_PHASE_MAP.get(category.strip())
            if phase is None:
                phase = ADDON_PHASE_MAP.get(prefix.group(1), "exploit") if prefix else "exploit"
            summary = (
                str(data.get("description", "") or "").strip().splitlines()[0]
                if str(data.get("description", "")).strip()
                else ""
            )
            out[f"{ADDON_VERB_PREFIX}{name}"] = {"summary": summary, "phase": phase}
    _ADDON_CACHE["key"] = key
    _ADDON_CACHE["rows"] = {name: dict(meta) for name, meta in out.items()}
    return out


def _poc_discoveries(config: VerbCatalogConfig) -> dict[str, dict[str, str]]:
    """Return catalogued PoC verbs as pseudo-verbs keyed ``poc:<name>``.

    Args:
        config: Active configuration; the sweep runs only when
            ``poc_catalog_path`` is set (the default config sets it, sandboxes
            do not).

    Returns:
        Mapping of ``poc:<name>`` to ``{summary, phase}`` metadata for
        every catalogued PoC; a failing parse yields no entries.
    """
    if config.poc_catalog_path is None:
        return {}
    try:
        from modules import poc_registry

        rows: dict[str, dict[str, str]] = {}
        for verb in poc_registry.poc_verbs(config.poc_catalog_path).values():
            summary = verb.title or verb.description
            rows[f"poc:{verb.name}"] = {"summary": summary[:200], "phase": verb.phase}
        return rows
    except Exception as exc:
        log.debug("poc catalog unavailable: %s", exc)
        return {}


def _all_discoveries(config: VerbCatalogConfig) -> dict[str, dict[str, str]]:
    """Merge shell commands, lazyaddon and PoC pseudo-verbs into one mapping."""
    discovered = index_commands(config)
    addon_rows = _addon_discoveries(config)
    for name, meta in addon_rows.items():
        discovered.setdefault(name, meta)
    poc_rows = _poc_discoveries(config)
    for name, meta in poc_rows.items():
        discovered.setdefault(name, meta)
    return discovered


def index_commands(config: VerbCatalogConfig | None = None) -> dict[str, dict[str, str]]:
    """Return discovered shell commands as ``{name: {summary, phase}}``.

    The configured index file is authoritative. When it is missing or
    unreadable the CLI bridge discovery covers the gap so the catalog
    never loses a command that exists in the shell.

    Args:
        config: Active configuration; defaults to the process config.

    Returns:
        Mapping of command name to ``{summary, phase}`` metadata.
    """
    cfg = config or _default_config()
    try:
        stat = cfg.index_path.stat()
        index_key: tuple | None = (str(cfg.index_path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        index_key = None
    if index_key is not None and _INDEX_CACHE["key"] == index_key and _INDEX_CACHE["rows"] is not None:
        return {name: dict(meta) for name, meta in _INDEX_CACHE["rows"].items()}
    discovered: dict[str, dict[str, str]] = {}
    try:
        if cfg.index_path.is_file():
            doc = json.loads(cfg.index_path.read_text(encoding="utf-8"))
            for row in doc.get("commands", []) if isinstance(doc, dict) else []:
                if row.get("duplicate_of") is not None:
                    continue
                name = str(row.get("name", ""))[3:]
                if name:
                    discovered[name] = {
                        "summary": str(row.get("summary") or ""),
                        "phase": str(row.get("phase") or ""),
                    }
    except (OSError, ValueError) as exc:
        log.warning("command index unreadable at %s: %s", cfg.index_path, exc)
        discovered = {}
    if not discovered:
        try:
            from modules.lazy_cli_bridge import cli_verbs

            discovered = {verb: {"summary": "", "phase": ""} for verb in cli_verbs()}
        except Exception:
            discovered = {}
    if index_key is not None and discovered:
        _INDEX_CACHE["key"] = index_key
        _INDEX_CACHE["rows"] = {name: dict(meta) for name, meta in discovered.items()}
    return discovered


def validate_catalog(data: Any) -> list[str]:
    """Validate one raw catalog document.

    Args:
        data: Parsed YAML document.

    Returns:
        Human-readable errors; an empty list means the document is valid.
    """
    if not isinstance(data, dict):
        return ["document must be a mapping"]
    errors: list[str] = []
    version = data.get("version")
    if isinstance(version, bool) or version != 1:
        errors.append(f"unsupported version: {version!r}")
    verbs = data.get("verbs")
    if verbs is None:
        return errors
    if not isinstance(verbs, dict):
        errors.append("verbs must be a mapping")
        return errors
    for name, entry in verbs.items():
        if not isinstance(entry, dict):
            errors.append(f"verb {name} must be a mapping")
            continue
        if not isinstance(entry.get("enabled", False), bool):
            errors.append(f"verb {name} enabled must be a boolean")
        for key in ("phase", "risk", "description", "source"):
            if key in entry and not isinstance(entry[key], str):
                errors.append(f"verb {name} {key} must be a string")
        phases = entry.get("phases")
        if phases is not None:
            if not isinstance(phases, list) or not all(isinstance(item, str) for item in phases):
                errors.append(f"verb {name} phases must be a list of strings")
    return errors


def load(config: VerbCatalogConfig | None = None) -> dict[str, dict[str, Any]]:
    """Return the raw catalog mapping ``{name: entry}``.

    Args:
        config: Active configuration; defaults to the process config.

    Returns:
        The parsed ``verbs`` mapping, or an empty mapping when the file
        is missing, oversized, or invalid.
    """
    cfg = config or _default_config()
    if yaml is None:
        log.warning("PyYAML is unavailable; verb catalog disabled")
        return {}
    try:
        stat = cfg.catalog_path.stat()
    except OSError:
        return {}
    if stat.st_size > cfg.max_yaml_bytes:
        return {}
    key = (str(cfg.catalog_path), stat.st_mtime_ns, stat.st_size)
    if _LOAD_CACHE["key"] == key and _LOAD_CACHE["verbs"] is not None:
        return {str(name): dict(entry) for name, entry in _LOAD_CACHE["verbs"].items()}
    try:
        with cfg.catalog_path.open("r", encoding="utf-8", errors="replace") as handle:
            data = _parse_yaml(handle)
    except Exception as exc:
        log.warning("verb catalog unreadable at %s: %s", cfg.catalog_path, exc)
        return {}
    if not isinstance(data, dict):
        log.warning("verb catalog at %s is not a mapping", cfg.catalog_path)
        return {}
    errors = validate_catalog(data)
    if errors:
        log.warning("verb catalog invalid at %s: %s", cfg.catalog_path, "; ".join(errors))
        return {}
    verbs = data.get("verbs") or {}
    result = {str(name): dict(entry) for name, entry in verbs.items() if isinstance(entry, dict)}
    _LOAD_CACHE["key"] = key
    _LOAD_CACHE["verbs"] = {name: dict(entry) for name, entry in result.items()}
    return result


def _entries_config_key(cfg: VerbCatalogConfig) -> tuple:
    """Return the cache identity of one catalog configuration."""
    directories = tuple(str(path) for path in cfg.extra_addons_dirs)
    return (
        str(cfg.catalog_path),
        str(cfg.index_path),
        str(cfg.addons_dir) if cfg.addons_dir is not None else "",
        directories,
        str(cfg.poc_catalog_path) if cfg.poc_catalog_path is not None else "",
        bool(cfg.default_enabled),
    )


def entries(config: VerbCatalogConfig | None = None) -> dict[str, dict[str, Any]]:
    """Return the catalog with defaults filled in, cached briefly.

    Args:
        config: Active configuration; defaults to the process config.

    Returns:
        Mapping of command name to entry with keys ``enabled``,
        ``phase``, ``risk``, ``description`` and ``source``.
    """
    cfg = config or _default_config()
    key = str(cfg.catalog_path)
    config_key = _entries_config_key(cfg)
    with _CACHE_LOCK:
        fresh = (
            _CACHE["path"] == key
            and _CACHE.get("config_key") == config_key
            and _CACHE["entries"] is not None
            and (time.monotonic() - float(_CACHE["at"])) < _CACHE_TTL_SEC
        )
        if fresh:
            return dict(_CACHE["entries"])
    discovered = _all_discoveries(cfg)
    raw = load(cfg)
    merged: dict[str, dict[str, Any]] = {}
    for name, meta in discovered.items():
        stored = dict(raw.get(name) or {})
        phase = str(stored.get("phase") or meta.get("phase") or "")
        if phase in ("", "uncategorized"):
            phase = _phase_fallback(name)
        merged[name] = {
            "enabled": bool(stored.get("enabled", cfg.default_enabled)),
            "phase": phase,
            "phases": _phases_for(stored, phase),
            "risk": str(stored.get("risk") or _risk_fallback(name)),
            "description": str(stored.get("description") or meta.get("summary") or ""),
            "source": str(stored.get("source") or ("addon" if name.startswith(ADDON_VERB_PREFIX) else "cli")),
        }
    for name, stored in raw.items():
        if name in merged:
            continue
        resolved_phase = str(stored.get("phase") or "") or _phase_fallback(name)
        merged[name] = {
            "enabled": bool(stored.get("enabled", cfg.default_enabled)),
            "phase": resolved_phase,
            "phases": _phases_for(stored, resolved_phase),
            "risk": str(stored.get("risk") or _risk_fallback(name)),
            "description": str(stored.get("description") or ""),
            "source": str(stored.get("source") or "cli"),
        }
    with _CACHE_LOCK:
        _CACHE["path"] = key
        _CACHE["config_key"] = config_key
        _CACHE["entries"] = dict(merged)
        _CACHE["at"] = time.monotonic()
    return dict(merged)


def catalog_enabled(name: str, config: VerbCatalogConfig | None = None) -> bool | None:
    """Return the catalog state of one verb.

    Args:
        name: Command name without the ``do_`` prefix.
        config: Active configuration; defaults to the process config.

    Returns:
        ``True``/``False`` when catalogued, ``None`` when unknown so the
        caller can apply its own fallback.
    """
    entry = entries(config).get(str(name or "").strip())
    return None if entry is None else bool(entry["enabled"])


def catalog_source(name: str, config: VerbCatalogConfig | None = None) -> str | None:
    """Return the catalog source of one verb, ``None`` when unknown.

    Args:
        name: Command name without the ``do_`` prefix.
        config: Active configuration; defaults to the process config.

    Returns:
        The source tag (``cli``, or another registered layer).
    """
    entry = entries(config).get(str(name or "").strip())
    return None if entry is None else str(entry["source"])


def set_enabled(name: str, enabled: bool, config: VerbCatalogConfig | None = None) -> dict[str, Any]:
    """Flip one verb in the YAML catalog atomically.

    Args:
        name: Command name without the ``do_`` prefix.
        enabled: New flag.
        config: Active configuration; defaults to the process config.

    Returns:
        The updated entry.

    Raises:
        KeyError: The command is not exposed by the shell.
        ValueError: The verb name is empty or the YAML cannot be written.
    """
    clean = str(name or "").strip()
    if not clean:
        raise ValueError("verb name is required")
    cfg = config or _default_config()
    discovered = _all_discoveries(cfg)
    addon_verb = clean.startswith(ADDON_VERB_PREFIX)
    poc_verb = clean.startswith(POC_VERB_PREFIX)
    with _WRITE_LOCK:
        if clean not in discovered and clean not in load(cfg):
            raise KeyError(f"unknown shell verb: {clean!r}")
        raw = load(cfg)
        entry = dict(raw.get(clean) or {})
        entry["enabled"] = bool(enabled)
        entry.setdefault("phase", discovered.get(clean, {}).get("phase") or _phase_fallback(clean))
        entry.setdefault("risk", _risk_fallback(clean))
        entry.setdefault("description", discovered.get(clean, {}).get("summary") or "")
        entry.setdefault("source", "addon" if addon_verb else ("poc" if poc_verb else "cli"))
        raw[clean] = entry
        _write(cfg, raw)
    _drop_cache(str(cfg.catalog_path))
    return dict(entry)


RISK_VALUES = frozenset({"safe", "exploit", "high"})


def set_metadata(name: str, phase: str = "", risk: str = "", config: VerbCatalogConfig | None = None) -> dict:
    """Update the phase and risk of one catalogued verb.

    Args:
        name: Verb name.
        phase: Kill-chain phase; unchanged when empty.
        risk: One of ``safe``, ``exploit`` or ``high``; unchanged when empty.
        config: Active configuration.

    Returns:
        The updated entry.

    Raises:
        KeyError: Unknown verb.
        ValueError: Unsupported risk value.
    """
    if risk and risk not in RISK_VALUES:
        raise ValueError(f"unsupported risk: {risk}")
    cfg = config or _default_config()
    with _WRITE_LOCK:
        raw = load(cfg)
        key = str(name)
        if key not in raw:
            raise KeyError(key)
        entry = dict(raw[key])
        if phase:
            entry["phase"] = str(phase)
        if risk:
            entry["risk"] = str(risk)
        raw[key] = entry
        _write(cfg, raw)
    _drop_cache(str(cfg.catalog_path))
    return entry


def sync(config: VerbCatalogConfig | None = None) -> dict[str, int]:
    """Materialise the discovered shell catalogue into the YAML file.

    Operator choices are preserved: entries keep their stored ``enabled``
    flag, today's built-ins default to enabled and every newly discovered
    command lands disabled. Commands that no longer exist are pruned.

    Args:
        config: Active configuration; defaults to the process config.

    Returns:
        Statistics ``{added, kept, removed, total, on, off}``.
    """
    cfg = config or _default_config()
    discovered = _all_discoveries(cfg)
    builtins = _builtin_names()
    with _WRITE_LOCK:
        raw = load(cfg)
        merged: dict[str, dict[str, Any]] = {}
        added = 0
        kept = 0
        for name, meta in discovered.items():
            addon_verb = name.startswith(ADDON_VERB_PREFIX)
            poc_verb = name.startswith(POC_VERB_PREFIX)
            stored = raw.get(name)
            if stored is None:
                merged[name] = {
                    "enabled": False if (addon_verb or poc_verb) else name in builtins,
                    "phase": meta.get("phase") or "",
                    "risk": _risk_fallback(name),
                    "description": meta.get("summary") or "",
                    "source": (
                        "addon" if addon_verb else ("poc" if poc_verb else ("builtin" if name in builtins else "cli"))
                    ),
                }
                added += 1
            else:
                entry = dict(stored)
                entry.setdefault("phase", meta.get("phase") or "")
                entry.setdefault("risk", _risk_fallback(name))
                entry.setdefault("description", meta.get("summary") or "")
                entry.setdefault("source", "builtin" if name in builtins else "cli")
                merged[name] = entry
                kept += 1
        removed = len(raw) - len([name for name in raw if name in discovered])
        _write(cfg, merged)
    _drop_cache(str(cfg.catalog_path))
    on = sum(1 for entry in merged.values() if entry["enabled"])
    return {
        "added": added,
        "kept": kept,
        "removed": max(0, removed),
        "total": len(merged),
        "on": on,
        "off": len(merged) - on,
    }


def _write(cfg: VerbCatalogConfig, verbs: dict[str, dict[str, Any]]) -> bool:
    """Persist the verb mapping atomically (tmp + rename).

    Args:
        cfg: Active configuration.
        verbs: Full verb mapping to store.

    Returns:
        ``True`` on success, ``False`` when the filesystem rejects it.
    """
    if yaml is None:
        return False
    try:
        cfg.catalog_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cfg.catalog_path.with_suffix(cfg.catalog_path.suffix + ".tmp")
        payload = {"version": cfg.version, "verbs": dict(sorted(verbs.items()))}
        tmp.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=False), encoding="utf-8")
        tmp.replace(cfg.catalog_path)
        return True
    except OSError as exc:
        log.warning("verb catalog write failed at %s: %s", cfg.catalog_path, exc)
        return False


def _drop_cache(path_key: str) -> None:
    """Invalidate the entries cache after a write."""
    with _CACHE_LOCK:
        if _CACHE["path"] in (None, path_key):
            _CACHE["entries"] = None
            _CACHE["at"] = 0.0


def stats(config: VerbCatalogConfig | None = None) -> dict[str, int]:
    """Summarise the catalog for the brief and the HTTP API.

    Args:
        config: Active configuration; defaults to the process config.

    Returns:
        ``{total, on, off}``.
    """
    table = entries(config)
    on = sum(1 for entry in table.values() if entry["enabled"])
    return {"total": len(table), "on": on, "off": len(table) - on}


def search(
    query: str = "",
    config: VerbCatalogConfig | None = None,
    phase: str = "",
    enabled: bool | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Search catalog entries by substring, phase and state.

    Args:
        query: Case-insensitive substring over name and description.
        config: Active configuration; defaults to the process config.
        phase: Optional exact kill-chain phase filter.
        enabled: Optional state filter.
        limit: Row cap; defaults to ``VerbCatalogConfig.search_limit``.

    Returns:
        Matching entries with the name injected, sorted by name.
    """
    cfg = config or _default_config()
    needle = (query or "").strip().lower()
    wanted_phase = (phase or "").strip().lower()
    cap = max(1, int(limit or cfg.search_limit))
    table = entries(cfg)
    out: list[dict[str, Any]] = []
    for name in sorted(table):
        entry = table[name]
        if enabled is not None and entry["enabled"] != enabled:
            continue
        if wanted_phase and entry["phase"] != wanted_phase:
            continue
        if needle and needle not in name.lower() and needle not in entry["description"].lower():
            continue
        out.append({"name": name, **entry})
        if len(out) >= cap:
            break
    return out


__all__ = [
    "BUILTIN_ENABLED_VERBS",
    "DEFAULT_CATALOG_PATH",
    "DEFAULT_INDEX_PATH",
    "VerbCatalogConfig",
    "catalog_enabled",
    "entries",
    "index_commands",
    "load",
    "RISK_VALUES",
    "search",
    "set_enabled",
    "set_metadata",
    "stats",
    "sync",
    "validate_catalog",
]
