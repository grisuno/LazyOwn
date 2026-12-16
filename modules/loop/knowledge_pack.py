"""Offline security taxonomy lookup for loop agents.

The pack gives the planner and the workers stable identifiers to plan against
and to cite in findings: MITRE ATT&CK techniques, OWASP WSTG tests and MITRE
CWE weaknesses. Lookup is local and deterministic; it never touches the
network. The data files keep their own licenses (see the pack's NOTICE).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SOURCES = ("attack", "wstg", "cwe")
DEFAULT_LIMIT = 5
MAX_LIMIT = 20
DESCRIPTION_CHARS = 400
_EXACT_ID_SCORE = 1000
_ID_PREFIX_SCORE = 500
_ID_CONTAINS_SCORE = 300
_NAME_SCORE = 120
_ALL_TOKENS_SCORE = 40
_TOKEN_SCORE = 5
_SPLIT_RE = re.compile(r"[^a-z0-9\-]+")
_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "knowledge"
_CACHE: dict[str, list[dict[str, Any]]] = {}


def _entries(source: str) -> list[dict[str, Any]]:
    """Load and cache one source's entries.

    Args:
        source: One of ``attack``, ``wstg`` or ``cwe``.

    Returns:
        The source's entry list.

    Raises:
        ValueError: Unknown source or missing/malformed data file.
    """
    key = str(source or "").strip().lower()
    if key not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)}")
    if key in _CACHE:
        return _CACHE[key]
    path = _DATA_DIR / f"{key}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"knowledge pack '{key}' unavailable: {exc}") from exc
    rows = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError(f"knowledge pack '{key}' has no entries")
    _CACHE[key] = [row for row in rows if isinstance(row, dict)]
    return _CACHE[key]


def _tokens(query: str) -> list[str]:
    """Split a query into lowercase search tokens."""
    return [token for token in _SPLIT_RE.split(str(query or "").lower()) if token]


def _score(entry: dict[str, Any], query: str, tokens: list[str]) -> int:
    """Score one entry against a query, exact identifiers winning."""
    entry_id = str(entry.get("id", "")).lower()
    name = str(entry.get("name", "")).lower()
    haystack = " ".join(
        [
            entry_id,
            name,
            " ".join(str(item) for item in entry.get("category", []) or []),
            str(entry.get("description", "")),
        ]
    ).lower()
    score = 0
    if entry_id == query:
        score += _EXACT_ID_SCORE
    elif entry_id.startswith(query):
        score += _ID_PREFIX_SCORE
    elif query and query in entry_id:
        score += _ID_CONTAINS_SCORE
    if query and query in name:
        score += _NAME_SCORE
    if tokens and all(token in haystack for token in tokens):
        score += _ALL_TOKENS_SCORE
    score += sum(_TOKEN_SCORE for token in tokens if token in haystack)
    return score


def lookup(source: str, query: str, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Return ranked entries for one source and query.

    Args:
        source: ``attack``, ``wstg`` or ``cwe``.
        query: Identifier (``T1190``, ``CWE-79``, ``WSTG-ATHN-01``) or keywords.
        limit: Maximum entries, clamped to 1..20.

    Returns:
        Mapping with ``source``, ``query``, ``count`` and compact ``entries``.

    Raises:
        ValueError: Unknown source or empty query.
    """
    text = str(query or "").strip()
    if not text:
        raise ValueError("query is required")
    try:
        size = int(limit)
    except (TypeError, ValueError):
        size = DEFAULT_LIMIT
    size = max(1, min(MAX_LIMIT, size))
    normalized = text.lower()
    tokens = _tokens(text)
    ranked: list[tuple[int, str, dict[str, Any]]] = []
    for entry in _entries(source):
        score = _score(entry, normalized, tokens)
        if score:
            ranked.append((score, str(entry.get("id", "")), entry))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    entries = [
        {
            "id": str(entry.get("id", "")),
            "name": str(entry.get("name", "")),
            "category": entry.get("category", []),
            "url": str(entry.get("url", "")),
            "description": str(entry.get("description", ""))[:DESCRIPTION_CHARS],
            "truncated": bool(entry.get("truncated", False))
            or len(str(entry.get("description", ""))) > DESCRIPTION_CHARS,
        }
        for _score_value, _entry_id, entry in ranked[:size]
    ]
    return {"source": str(source).lower(), "query": text, "count": len(entries), "entries": entries}


def render(source: str, query: str, limit: int = DEFAULT_LIMIT) -> str:
    """Render :func:`lookup` as compact JSON for a tool result."""
    return json.dumps(lookup(source, query, limit), ensure_ascii=False)


def source_titles() -> dict[str, str]:
    """Return each source's display title."""
    titles: dict[str, str] = {}
    for source in SOURCES:
        try:
            payload = json.loads((_DATA_DIR / f"{source}.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("title"):
            titles[source] = str(payload["title"])
    return titles
