"""Class playbook: map CVE evidence to the next LazyOwn commands.

Ported from CVEDeck's per-vulnerability playbook idea (tools, remediation and
primers per bug class), rebranded as data: ``config/feed_playbook.yaml``
declares one entry per class with its CWE ids, keyword signals and ordered
LazyOwn commands. This module only loads and queries that catalogue, so
extending it is editing YAML, never Python.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CATALOG_PATH = BASE_DIR / "config" / "feed_playbook.yaml"
MAX_BYTES = 200_000
MAX_COMMANDS = 8

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"stamp": None, "classes": None}


@dataclass(frozen=True)
class ClassHint:
    """One bug-class entry of the playbook.

    Attributes:
        slug: Class identifier (``sqli``).
        title: Human title.
        cwes: CWE numbers that select it.
        keywords: Lower-case text signals that select it.
        commands: Ordered LazyOwn commands.
    """

    slug: str
    title: str
    cwes: tuple[int, ...] = ()
    keywords: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()


def _stamp(path: Path) -> tuple:
    """Return a change-detection stamp for the catalogue file."""
    try:
        stat = path.stat()
        return (int(stat.st_mtime), int(stat.st_size))
    except OSError:
        return (0, 0)


def _parse(path: Path) -> dict[str, ClassHint]:
    """Parse the playbook YAML into class hints."""
    try:
        if path.stat().st_size > MAX_BYTES or yaml is None:
            return {}
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    classes = doc.get("classes") if isinstance(doc, Mapping) else None
    if not isinstance(classes, Mapping):
        return {}
    out: dict[str, ClassHint] = {}
    for slug, entry in classes.items():
        if not isinstance(entry, Mapping):
            continue
        cwes: list[int] = []
        for item in entry.get("cwes") or []:
            try:
                cwes.append(int(str(item).replace("CWE-", "")))
            except ValueError:
                continue
        out[str(slug)] = ClassHint(
            slug=str(slug),
            title=str(entry.get("title") or slug),
            cwes=tuple(cwes),
            keywords=tuple(str(word).strip().lower() for word in entry.get("keywords") or [] if str(word).strip()),
            commands=tuple(str(cmd).strip() for cmd in entry.get("commands") or [] if str(cmd).strip()),
        )
    return out


def load(path: Path | str | None = None) -> dict[str, ClassHint]:
    """Return the class catalogue, cached against the file stamp.

    Args:
        path: Catalogue override (tests); the repo file by default.

    Returns:
        Ordered slug -> hint mapping; empty when unreadable.
    """
    catalog = Path(path) if path is not None else CATALOG_PATH
    stamp = _stamp(catalog)
    with _LOCK:
        if path is None and _CACHE["stamp"] == stamp and _CACHE["classes"] is not None:
            return dict(_CACHE["classes"])
    classes = _parse(catalog)
    if path is None:
        with _LOCK:
            _CACHE.update({"stamp": stamp, "classes": classes})
    return classes


def _cwe_number(value: str) -> int | None:
    """Parse ``CWE-89``/``89`` into 89."""
    text = str(value or "").strip().upper()
    if text.startswith("CWE-"):
        text = text[4:]
    try:
        return int(text)
    except ValueError:
        return None


def classes_for(cwes: Sequence[str] = (), text: str = "") -> list[ClassHint]:
    """Return the classes selected by CWE ids and free text.

    Args:
        cwes: CWE identifiers.
        text: Additional signal text (title, description).

    Returns:
        Matching hints in catalogue order.
    """
    numbers = {number for number in (_cwe_number(cwe) for cwe in cwes) if number is not None}
    haystack = str(text or "").lower()
    out: list[ClassHint] = []
    for hint in load().values():
        if numbers and set(hint.cwes) & numbers:
            out.append(hint)
            continue
        if haystack and any(keyword in haystack for keyword in hint.keywords):
            out.append(hint)
    return out


def commands_for_cwes(cwes: Sequence[str] = (), text: str = "") -> list[str]:
    """Return deduplicated, ordered LazyOwn commands for a bug class.

    Args:
        cwes: CWE identifiers.
        text: Additional signal text.

    Returns:
        At most :data:`MAX_COMMANDS` commands.
    """
    out: list[str] = []
    for hint in classes_for(cwes, text):
        for command in hint.commands:
            if command not in out:
                out.append(command)
    return out[:MAX_COMMANDS]


def commands_for_intel(intel: Mapping[str, Any]) -> list[str]:
    """Return next commands for one :func:`modules.lazy_feeds.intel.cve_intel` record.

    Args:
        intel: Intelligence record.

    Returns:
        Class commands first, then evidence-specific follow-ups.
    """
    cve = str(intel.get("cve", "") or "")
    title = str(intel.get("title", "") or "")
    nvd = intel.get("nvd") or {}
    commands = commands_for_cwes([str(cwe) for cwe in nvd.get("cwes") or intel.get("cwes") or []], title)
    exploit_sources = intel.get("exploits") or {}
    stock_ids = [str(item) for item in intel.get("stock_ids") or []]
    if stock_ids:
        commands.append(f"atomic_exploit run --id {stock_ids[0]} --rhost <target>")
    if exploit_sources.get("vulhub"):
        commands.append(f"lazyfeed lab {cve}")
    if not commands:
        commands.append(f"lazyfeed stock --cve {cve}")
    deduped: list[str] = []
    for command in commands:
        if command not in deduped:
            deduped.append(command)
    return deduped[:MAX_COMMANDS]


__all__ = [
    "CATALOG_PATH",
    "ClassHint",
    "classes_for",
    "commands_for_cwes",
    "commands_for_intel",
    "load",
]
