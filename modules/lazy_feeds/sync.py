"""Sync orchestration: feed YAML -> downloads -> parser rows -> artefact.

One sync is idempotent and crash-safe: rows are parsed in memory first and
only then written atomically, so a failed download or a malformed document
leaves the previous artefact intact. Freshness is per URL (TTL plus HTTP
validators), so an unchanged feed re-parses nothing. Network failures
degrade to the cached copy and are reported, never raised.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from modules.lazy_feeds import http, parsers, registry, store

MAX_ROWS = 2_000_000


class FeedSyncError(RuntimeError):
    """Raised when a feed cannot be synced at all (unknown feed or parser)."""


@dataclass
class SyncResult:
    """Outcome of one feed sync.

    Attributes:
        name: Feed name.
        ok: True when rows were parsed and the artefact written.
        rows: Number of parsed rows.
        sources: URLs that produced rows.
        skipped: URLs up to date, unchanged or unavailable.
        warnings: Human-readable non-fatal failures.
        artefact: Written artefact path ('' when nothing was written).
        duration_sec: Wall-clock parse time.
    """

    name: str
    ok: bool = False
    rows: int = 0
    sources: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    artefact: str = ""
    duration_sec: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view."""
        return {
            "name": self.name,
            "ok": self.ok,
            "rows": self.rows,
            "sources": list(self.sources),
            "skipped": list(self.skipped),
            "warnings": list(self.warnings),
            "artefact": self.artefact,
            "duration_sec": round(self.duration_sec, 2),
        }


def _collect(
    spec,
    urls: list[str],
    *,
    force: bool,
    result: SyncResult,
) -> list[tuple[str, bytes]]:
    """Fetch every URL and return the documents worth parsing.

    Args:
        spec: Feed spec.
        urls: Expanded endpoint URLs.
        force: Ignore cache freshness.
        result: Result being filled (sources, skipped, warnings).

    Returns:
        ``(url, payload)`` pairs; unchanged URLs are included only when no
        artefact exists yet, so the first run after a cache hit rebuilds it.
    """
    have_artefact = store.artifact_path(spec.name).exists()
    documents: list[tuple[str, bytes]] = []
    for url in urls:
        fetched = http.fetch(url, ttl_sec=spec.ttl_sec, max_bytes=spec.max_bytes, force=force)
        if fetched.payload is None:
            result.skipped.append(url)
            if fetched.error:
                result.warnings.append(f"{url}: {fetched.error}")
            continue
        if fetched.status == http.STATUS_NOT_MODIFIED:
            result.skipped.append(url)
            if not have_artefact:
                documents.append((url, fetched.payload))
            continue
        if fetched.stale:
            result.warnings.append(f"{url}: stale cache ({fetched.error})")
        documents.append((url, fetched.payload))
        result.sources.append(url)
    return documents


def sync(
    name: str,
    *,
    force: bool = False,
    overrides: Mapping[str, Any] | None = None,
) -> SyncResult:
    """Sync one declared feed.

    Args:
        name: Feed name (``kev``; ``cve_kev`` is normalized).
        force: Ignore cache freshness and HTTP validators.
        overrides: CLI parameter overrides (``years``, ``ecosystems``).

    Returns:
        A :class:`SyncResult`; ``ok`` is False when nothing was parsed.

    Raises:
        FeedSyncError: When the feed or its parser is not declared.
    """
    spec = registry.get(name)
    if spec is None:
        raise FeedSyncError(f"unknown feed {name!r}; see `lazyfeed list`")
    parser = parsers.get(spec.parser)
    if parser is None:
        raise FeedSyncError(f"feed {spec.name!r} declares unknown parser {spec.parser!r}")
    merged = dict(spec.params)
    for key, value in (overrides or {}).items():
        if value is not None:
            merged[str(key)] = value
    urls = spec.endpoint_urls(overrides)
    result = SyncResult(name=spec.name)
    if not urls:
        result.warnings.append("no endpoint configured")
        return result
    documents = _collect(spec, urls, force=force, result=result)
    if not documents:
        doc = store.load_doc(spec.name)
        if doc is not None and not force:
            result.ok = True
            result.rows = int(doc.get("count") or 0)
            result.artefact = str(store.artifact_path(spec.name))
        return result
    started = time.time()
    rows = parser.parse(documents, merged)
    result.duration_sec = time.time() - started
    if len(rows) > MAX_ROWS:
        result.warnings.append(f"row cap {MAX_ROWS} reached; artefact truncated")
        rows = rows[:MAX_ROWS]
    if not rows:
        result.warnings.append("parser produced no rows")
        return result
    try:
        path = store.save_rows(spec.name, rows, result.sources)
    except OSError as exc:
        result.warnings.append(f"artefact write failed: {exc}")
        return result
    result.ok = True
    result.rows = len(rows)
    result.artefact = str(path)
    return result


def sync_all(
    names: list[str] | None = None,
    *,
    force: bool = False,
    overrides: Mapping[str, Any] | None = None,
) -> list[SyncResult]:
    """Sync several feeds in declaration order.

    Args:
        names: Feed names; every enabled feed when omitted.
        force: Ignore caches.
        overrides: CLI parameter overrides applied only to feeds that
            declare the key, so ``--years`` never leaks into ``osv``.

    Returns:
        One result per requested feed; unknown names become failed results.
    """
    targets = names or registry.names(only_enabled=True)
    results: list[SyncResult] = []
    for name in targets:
        try:
            spec = registry.get(name)
            per_feed = {key: value for key, value in (overrides or {}).items() if spec and key in spec.params}
            results.append(sync(name, force=force, overrides=per_feed))
        except FeedSyncError as exc:
            results.append(SyncResult(name=str(name), warnings=[str(exc)]))
    return results


__all__ = ["FeedSyncError", "MAX_ROWS", "SyncResult", "sync", "sync_all"]
