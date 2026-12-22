"""Shared catalogue contract for gym lab scenarios.

Gym indices map vectors to exploit specs and chains. This module owns the
validation and summary logic once; scenario modules bind their index path,
catalogue directories and logging identity.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

MAX_INDEX_BYTES = 200_000
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
REQUIRED = ("id", "name", "mitre", "port", "service", "severity", "exploit", "chain")


def load_yaml(path: Path, max_bytes: int = MAX_INDEX_BYTES, logger: logging.Logger | None = None) -> dict:
    """Read a YAML mapping with a size cap.

    Args:
        path: YAML file to read.
        max_bytes: Maximum accepted file size.
        logger: Optional logger for unreadable index warnings.

    Returns:
        The decoded mapping, or ``{}`` on failure or a non-mapping document.
    """
    if not path.is_file() or path.stat().st_size > max_bytes:
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        if logger is not None:
            logger.warning("gym index unreadable: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def load_index(
    path: Path | str,
    max_bytes: int = MAX_INDEX_BYTES,
    logger: logging.Logger | None = None,
) -> dict:
    """Load the gym index, returning an empty mapping on failure."""
    return load_yaml(Path(path), max_bytes, logger)


def vulnerabilities(
    path: Path | str,
    max_bytes: int = MAX_INDEX_BYTES,
    logger: logging.Logger | None = None,
) -> list[dict]:
    """Return every indexed lab vector."""
    entries = load_index(path, max_bytes, logger).get("vulnerabilities") or []
    return [dict(item) for item in entries if isinstance(item, dict)]


def get(
    vuln_id: str,
    path: Path | str,
    max_bytes: int = MAX_INDEX_BYTES,
    logger: logging.Logger | None = None,
) -> dict | None:
    """Return one lab vector by id, or None."""
    wanted = str(vuln_id or "").strip()
    for item in vulnerabilities(path, max_bytes, logger):
        if item.get("id") == wanted:
            return item
    return None


def chain_for(
    vuln_id: str,
    path: Path | str,
    chains_dir: Path,
    max_bytes: int = MAX_INDEX_BYTES,
    logger: logging.Logger | None = None,
):
    """Return the resolved chain for one lab vector, or None."""
    item = get(vuln_id, path, max_bytes, logger)
    if item is None:
        return None
    from modules.chain_registry import get as get_chain

    return get_chain(str(item.get("chain", "")), chains_dir)


def exploit_for(
    vuln_id: str,
    path: Path | str,
    exploits_dir: Path,
    max_bytes: int = MAX_INDEX_BYTES,
    logger: logging.Logger | None = None,
):
    """Return the exploit spec for one lab vector, or None."""
    item = get(vuln_id, path, max_bytes, logger)
    if item is None:
        return None
    from modules.atomic_exploit_bridge import load_all

    return load_all(exploits_dir).get(str(item.get("exploit", "")))


def validate_matrix(
    path: Path | str,
    exploits_dir: Path,
    chains_dir: Path,
    max_bytes: int = MAX_INDEX_BYTES,
    logger: logging.Logger | None = None,
    id_re: re.Pattern[str] = ID_RE,
    required: tuple[str, ...] = REQUIRED,
    duplicate_prefix: bool = False,
) -> list[str]:
    """Validate the index, exploit files and chains as one matrix."""
    errors: list[str] = []
    index = load_index(path, max_bytes, logger)
    if not index:
        return [f"index unreadable or missing: {path}"]
    if index.get("version") != 1:
        errors.append(f"unsupported index version: {index.get('version')!r}")
    entries = index.get("vulnerabilities")
    if not isinstance(entries, list) or not entries:
        return ["vulnerabilities must be a non-empty list"]
    try:
        from modules.atomic_exploit_bridge import load_all as load_exploits
        from modules.chain_registry import load_all as load_chains

        exploits = load_exploits(exploits_dir)
        chains = load_chains(chains_dir)
    except Exception as exc:
        return [f"catalogue unavailable: {exc}"]
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            errors.append("vulnerability entry must be a mapping")
            continue
        vuln_id = str(entry.get("id", "") or "")
        for key in required:
            if not str(entry.get(key, "") or "").strip():
                errors.append(f"{vuln_id}: missing {key}")
        if not id_re.match(vuln_id):
            errors.append(f"invalid vulnerability id: {vuln_id!r}")
            continue
        if vuln_id in seen:
            prefix = f"{vuln_id}: " if duplicate_prefix else ""
            errors.append(f"{prefix}duplicate vulnerability id: {vuln_id!r}")
        seen.add(vuln_id)
        exploit_id = str(entry.get("exploit", "") or "")
        chain_id = str(entry.get("chain", "") or "")
        if exploit_id and exploit_id not in exploits:
            errors.append(f"{vuln_id}: exploit {exploit_id!r} not loaded")
        if chain_id:
            chain = chains.get(chain_id)
            if chain is None:
                errors.append(f"{vuln_id}: chain {chain_id!r} not loaded")
            else:
                if str(chain.defaults.get("exploit", "")) != exploit_id:
                    errors.append(f"{vuln_id}: chain exploit default does not match {exploit_id!r}")
                if str(chain.defaults.get("vuln", "")) != vuln_id:
                    errors.append(f"{vuln_id}: chain vuln default does not match")
    return errors


def summary(
    path: Path | str,
    exploits_dir: Path,
    chains_dir: Path,
    max_bytes: int = MAX_INDEX_BYTES,
    logger: logging.Logger | None = None,
    id_re: re.Pattern[str] = ID_RE,
    required: tuple[str, ...] = REQUIRED,
    duplicate_prefix: bool = False,
) -> dict[str, Any]:
    """Return counts by severity and service for operators."""
    entries = vulnerabilities(path, max_bytes, logger)
    by_severity: dict[str, int] = {}
    by_service: dict[str, int] = {}
    for item in entries:
        severity = str(item.get("severity", "unknown") or "unknown")
        service = str(item.get("service", "unknown") or "unknown")
        by_severity[severity] = by_severity.get(severity, 0) + 1
        by_service[service] = by_service.get(service, 0) + 1
    return {
        "target": load_index(path, max_bytes, logger).get("target", ""),
        "vulnerabilities": len(entries),
        "by_severity": dict(sorted(by_severity.items())),
        "by_service": dict(sorted(by_service.items())),
        "errors": validate_matrix(
            path,
            exploits_dir,
            chains_dir,
            max_bytes,
            logger,
            id_re,
            required,
            duplicate_prefix,
        ),
    }


__all__ = [
    "ID_RE",
    "MAX_INDEX_BYTES",
    "REQUIRED",
    "chain_for",
    "exploit_for",
    "get",
    "load_index",
    "load_yaml",
    "summary",
    "validate_matrix",
    "vulnerabilities",
]
