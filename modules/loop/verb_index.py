"""BM25 retrieval over the routable verb catalog and declared manifests.

The worker prompt has hundreds of candidate verbs; ranking by keyword overlap
alone lets common words drown specific tools. This module builds a small
in-memory BM25 index over every cataloged verb (name, description, manifest
keywords/title/phase/MITRE ids) and returns the top matches for an intent.
It is pure and fail-soft: a missing catalog yields an empty index.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

TOKEN_RE = re.compile(r"[a-z0-9_]{3,}")
BM25_K1 = 1.5
BM25_B = 0.75
MAX_QUERY_TOKENS = 24


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(str(text or "").lower())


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
    docs = _documents(entries, manifests)
    if enabled_only:
        docs = {name: row for name, row in docs.items() if row["enabled"]}
    query_tokens = _tokens(query)[:MAX_QUERY_TOKENS]
    if not docs or not query_tokens:
        return []
    count = len(docs)
    avg_length = sum(row["length"] for row in docs.values()) / max(1, count) or 1.0
    doc_freq: Counter[str] = Counter()
    for row in docs.values():
        doc_freq.update(set(row["tokens"]))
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


__all__ = ["BM25_B", "BM25_K1", "search"]
