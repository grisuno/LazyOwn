"""BM25 retrieval over the routable verb catalog and declared manifests.

The worker prompt has hundreds of candidate verbs; ranking by keyword overlap
alone lets common words drown specific tools. This module builds a small
in-memory BM25 index over every cataloged verb (name, description, manifest
keywords/title/phase/MITRE ids) and returns the top matches for an intent.
It is pure and fail-soft: a missing catalog yields an empty index.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
from collections import Counter
from collections.abc import Mapping
from typing import Any

TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")
BM25_K1 = 1.5
BM25_B = 0.75
MAX_QUERY_TOKENS = 24
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "from",
        "with",
        "that",
        "this",
        "into",
        "onto",
        "over",
        "under",
        "use",
        "run",
        "using",
        "via",
        "per",
        "all",
        "any",
        "not",
        "are",
        "was",
        "were",
        "has",
        "have",
        "had",
        "will",
        "can",
        "may",
        "its",
        "our",
        "your",
        "their",
        "out",
        "off",
        "too",
        "also",
        "then",
        "than",
        "when",
        "where",
        "which",
        "who",
        "why",
        "how",
    }
)
_CACHE_LOCK = threading.Lock()
_INDEX_CACHE: dict[tuple, object] = {}
_MAX_CACHE_ENTRIES = 12


def _tokens(text: str) -> list[str]:
    return [token for token in TOKEN_RE.findall(str(text or "").lower()) if token not in _STOPWORDS]


def _catalog_fingerprint(entries: Mapping[str, Any], manifests: Mapping[str, Any]) -> str:
    """Return a stable digest over the catalog and manifest inputs."""
    parts: list[tuple] = []
    for name, row in sorted((entries or {}).items()):
        data = row if isinstance(row, Mapping) else {}
        parts.append(
            (
                "v",
                str(name),
                bool(data.get("enabled")),
                str(data.get("phase", "") or ""),
                str(data.get("description", "") or ""),
                str(data.get("source", "") or ""),
            )
        )
    for name, manifest in sorted((manifests or {}).items()):
        parts.append(
            (
                "m",
                str(name),
                str(getattr(manifest, "title", "") or ""),
                str(getattr(manifest, "description", "") or ""),
                str(getattr(manifest, "phase", "") or ""),
                tuple(str(item) for item in (getattr(manifest, "keywords", ()) or ())),
                tuple(str(item) for item in (getattr(manifest, "mitre", ()) or ())),
            )
        )
    return hashlib.sha1(repr(parts).encode("utf-8", "replace")).hexdigest()


def _sources(
    entries: Mapping[str, Any] | None,
    manifests: Mapping[str, Any] | None,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Resolve the catalog sources when overrides are omitted."""
    if entries is None:
        try:
            from modules.verb_catalog import entries as catalog_entries

            entries = catalog_entries()
        except Exception:
            entries = {}
    if manifests is None:
        try:
            from modules.verb_manifest import manifests as loaded_manifests

            manifests = loaded_manifests()
        except Exception:
            manifests = {}
    return entries or {}, manifests or {}


def _index(
    entries: Mapping[str, Any],
    manifests: Mapping[str, Any],
    *,
    enabled_only: bool,
) -> tuple[dict[str, dict[str, Any]], Counter[str], float]:
    """Return cached ``(docs, doc_freq, avg_length)`` for one catalog version."""
    fingerprint = _catalog_fingerprint(entries, manifests)
    key = (fingerprint, bool(enabled_only))
    with _CACHE_LOCK:
        cache = _INDEX_CACHE.get(key)
        if cache is not None:
            return cache  # type: ignore[return-value]
        base_key = ("base", fingerprint)
        base = _INDEX_CACHE.get(base_key)
    if base is None:
        docs_all = _documents(entries, manifests)
        base = docs_all
        with _CACHE_LOCK:
            _INDEX_CACHE[base_key] = base
            while len(_INDEX_CACHE) > _MAX_CACHE_ENTRIES:
                _INDEX_CACHE.pop(next(iter(_INDEX_CACHE)))
    docs = {name: row for name, row in base.items() if not enabled_only or row["enabled"]}
    doc_freq: Counter[str] = Counter()
    for row in docs.values():
        doc_freq.update(set(row["tokens"]))
    avg_length = sum(row["length"] for row in docs.values()) / max(1, len(docs)) or 1.0
    result = (docs, doc_freq, avg_length)
    with _CACHE_LOCK:
        _INDEX_CACHE[key] = result
        while len(_INDEX_CACHE) > _MAX_CACHE_ENTRIES:
            _INDEX_CACHE.pop(next(iter(_INDEX_CACHE)))
    return result


def _documents(
    entries: Mapping[str, Any] | None = None,
    manifests: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    if entries is None:
        try:
            from modules.verb_catalog import entries as catalog_entries

            entries = catalog_entries()
        except Exception:
            entries = {}
    if manifests is None:
        try:
            from modules.verb_manifest import manifests as loaded_manifests

            manifests = loaded_manifests()
        except Exception:
            manifests = {}
    docs: dict[str, dict[str, Any]] = {}
    for name, entry in (entries or {}).items():
        row = dict(entry or {})
        manifest = (manifests or {}).get(name)
        pieces = [name.replace("_", " "), str(row.get("description", "") or ""), str(row.get("phase", "") or "")]
        if manifest is not None:
            pieces.extend(
                [
                    str(getattr(manifest, "title", "") or ""),
                    str(getattr(manifest, "description", "") or ""),
                    str(getattr(manifest, "phase", "") or ""),
                    " ".join(str(item) for item in (getattr(manifest, "keywords", ()) or ())),
                    " ".join(str(item) for item in (getattr(manifest, "mitre", ()) or ())),
                ]
            )
        tokens = _tokens(" ".join(pieces))
        docs[str(name)] = {
            "verb": str(name),
            "description": str(row.get("description", "") or ""),
            "phase": str(row.get("phase", "") or ""),
            "source": str(row.get("source", "") or ""),
            "enabled": bool(row.get("enabled", False)),
            "tokens": tokens,
            "counts": Counter(tokens),
            "length": len(tokens),
        }
    return docs


def search(
    query: str,
    *,
    limit: int = 8,
    enabled_only: bool = False,
    entries: Mapping[str, Any] | None = None,
    manifests: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return the verbs most relevant to ``query`` under BM25.

    Args:
        query: Intent text.
        limit: Maximum results.
        enabled_only: Restrict to catalog-enabled verbs.
        entries: Optional catalog entries override.
        manifests: Optional manifest mapping override.

    Returns:
        Ranked rows with ``verb``, ``score``, ``description``, ``phase``,
        ``source`` and ``enabled``; empty when nothing matches.
    """
    source_entries, source_manifests = _sources(entries, manifests)
    docs, doc_freq, avg_length = _index(source_entries, source_manifests, enabled_only=enabled_only)
    query_tokens = _tokens(query)[:MAX_QUERY_TOKENS]
    if not docs or not query_tokens:
        return []
    count = len(docs)
    scored: list[tuple[float, str]] = []
    for name, row in docs.items():
        score = 0.0
        norm = BM25_K1 * (1 - BM25_B + BM25_B * (row["length"] / avg_length))
        for token in set(query_tokens):
            frequency = row["counts"].get(token, 0)
            if not frequency:
                continue
            df = doc_freq.get(token, 0)
            idf = math.log(1 + (count - df + 0.5) / (df + 0.5))
            score += idf * (frequency * (BM25_K1 + 1)) / (frequency + norm)
        if score > 0:
            scored.append((round(score, 4), name))
    scored.sort(key=lambda item: (-item[0], item[1]))
    out: list[dict[str, Any]] = []
    for score, name in scored[: max(1, int(limit or 8))]:
        row = docs[name]
        out.append(
            {
                "verb": row["verb"],
                "score": score,
                "description": row["description"],
                "phase": row["phase"],
                "source": row["source"],
                "enabled": row["enabled"],
            }
        )
    return out


__all__ = ["BM25_B", "BM25_K1", "TOKEN_RE", "search"]
