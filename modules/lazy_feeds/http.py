"""Bounded, cached HTTP downloads for the feed engine.

One responsibility: turn a URL plus a TTL into bytes, reusing the on-disk
cache whenever the server says nothing changed. Compared with the lab
artefact downloader this one is a *cache client* - conditional GET (ETag /
Last-Modified), stale-while-error fallback and no extraction - while it
shares the same security posture: http(s) only through
:func:`core.safe_exec.validate_url`, a hard byte cap, an atomic write and a
wall-clock deadline that also bounds DNS resolution.

Network access honours ``LAZYOWN_CVE_FEEDS`` (same switch as
:mod:`modules.lazy_cve_feed`): disabled means cache-only.
"""

from __future__ import annotations

import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.deadline import bounded_call
from core.urls import validate_fetch_url
from modules.lazy_feeds import store

USER_AGENT = "LazyOwn feed engine (self-hosted red-team framework)"
HTTP_TIMEOUT_SEC = 30
DNS_GRACE_SEC = 5.0
RETRIES = 3
RETRY_BACKOFF_SEC = 4
CHUNK = 65536

STATUS_OK = "ok"
STATUS_NOT_MODIFIED = "not_modified"
STATUS_ERROR = "error"


@dataclass(frozen=True)
class FetchResult:
    """Outcome of one cached download.

    Attributes:
        url: Source URL.
        status: ``ok``, ``not_modified`` or ``error``.
        payload: Document bytes when available.
        from_cache: True when no network read was needed.
        stale: True when a failed fetch fell back to older cached bytes.
        error: Human-readable failure detail ('' on success).
    """

    url: str
    status: str
    payload: bytes | None = None
    from_cache: bool = False
    stale: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        """Return True when bytes are available (fresh or stale)."""
        return self.status in (STATUS_OK, STATUS_NOT_MODIFIED) and self.payload is not None


def network_enabled() -> bool:
    """Return True unless ``LAZYOWN_CVE_FEEDS`` explicitly disables downloads."""
    return os.environ.get("LAZYOWN_CVE_FEEDS", "1").strip().lower() not in ("0", "false", "no")


def _default_open(request: urllib.request.Request, timeout: float):
    """Open one request with urllib (the injectable network seam)."""
    return urllib.request.urlopen(request, timeout=timeout)  # noqa: S310  # nosec B310 - URL validated


_OPEN: Callable[[urllib.request.Request, float], Any] = _default_open


def _read_cached(path) -> bytes | None:
    """Return cached bytes, None when absent or unreadable."""
    try:
        return path.read_bytes()
    except OSError:
        return None


def _header(response: Any, name: str) -> str:
    """Return one response header as text ('' when absent)."""
    try:
        value = response.headers.get(name)
    except Exception:
        return ""
    return str(value or "")


def _download(url: str, max_bytes: int, headers: dict[str, str]) -> tuple[bytes | None, str, str, str]:
    """Download one URL under the byte cap.

    Args:
        url: Validated URL.
        max_bytes: Hard byte cap.
        headers: Extra request headers (conditional GET).

    Returns:
        ``(payload, etag, last_modified, error)``; payload None on failure
        or when the server answered 304.
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})

    def _run() -> tuple[bytes | None, str, str, str]:
        try:
            response = _OPEN(request, HTTP_TIMEOUT_SEC)
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                return None, _header(exc, "ETag"), _header(exc, "Last-Modified"), "not_modified"
            return None, "", "", f"HTTP {exc.code}"
        except Exception as exc:
            return None, "", "", str(exc)
        try:
            etag = _header(response, "ETag")
            last_modified = _header(response, "Last-Modified")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return None, etag, last_modified, f"download exceeds {max_bytes} bytes"
                chunks.append(chunk)
            return b"".join(chunks), etag, last_modified, ""
        except Exception as exc:
            return None, "", "", str(exc)
        finally:
            try:
                response.close()
            except Exception:
                pass

    result = bounded_call(_run, HTTP_TIMEOUT_SEC + DNS_GRACE_SEC)
    if result is None:
        return None, "", "", "download timed out"
    return result


def fetch(
    url: str,
    *,
    ttl_sec: int,
    max_bytes: int,
    force: bool = False,
) -> FetchResult:
    """Fetch one URL through the on-disk cache.

    Args:
        url: Source URL (http/https).
        ttl_sec: Cache freshness window.
        max_bytes: Hard download byte cap.
        force: Ignore freshness and conditional headers.

    Returns:
        A :class:`FetchResult`; never raises for network problems.
    """
    try:
        url = validate_fetch_url(url)
    except ValueError as exc:
        return FetchResult(url=str(url), status=STATUS_ERROR, error=str(exc))
    raw = store.raw_path(url)
    meta = store.meta_for(url)
    cached = _read_cached(raw)
    fetched_at = float(meta.get("fetched_at", 0) or 0)
    fresh = cached is not None and (time.time() - fetched_at) < max(1, int(ttl_sec))
    if fresh and not force:
        return FetchResult(url=url, status=STATUS_OK, payload=cached, from_cache=True)
    if not network_enabled():
        if cached is not None:
            return FetchResult(url=url, status=STATUS_OK, payload=cached, from_cache=True, stale=True, error="network disabled")
        return FetchResult(url=url, status=STATUS_ERROR, error="network disabled and no cache")
    headers: dict[str, str] = {}
    if cached is not None and not force:
        if meta.get("etag"):
            headers["If-None-Match"] = str(meta["etag"])
        if meta.get("last_modified"):
            headers["If-Modified-Since"] = str(meta["last_modified"])
    last_error = ""
    for attempt in range(1, RETRIES + 1):
        payload, etag, last_modified, error = _download(url, max_bytes, headers)
        if error == "not_modified":
            store.update_meta(url, fetched_at=int(time.time()))
            return FetchResult(url=url, status=STATUS_NOT_MODIFIED, payload=cached, from_cache=True)
        if payload is not None:
            if cached is not None and etag and etag == meta.get("etag") and not force:
                store.update_meta(url, fetched_at=int(time.time()))
                return FetchResult(url=url, status=STATUS_NOT_MODIFIED, payload=cached, from_cache=True)
            try:
                store.raw_path(url).parent.mkdir(parents=True, exist_ok=True)
                from core.atomic_store import write_bytes_atomic

                write_bytes_atomic(raw, payload)
            except OSError as exc:
                return FetchResult(url=url, status=STATUS_ERROR, error=f"cache write failed: {exc}")
            store.update_meta(
                url,
                etag=etag,
                last_modified=last_modified,
                fetched_at=int(time.time()),
                sha256=store.sha256(payload),
                bytes=len(payload),
            )
            return FetchResult(url=url, status=STATUS_OK, payload=payload)
        last_error = error
        if attempt < RETRIES:
            time.sleep(RETRY_BACKOFF_SEC * attempt)
    if cached is not None:
        return FetchResult(url=url, status=STATUS_OK, payload=cached, from_cache=True, stale=True, error=last_error)
    return FetchResult(url=url, status=STATUS_ERROR, error=last_error)


__all__ = [
    "FetchResult",
    "HTTP_TIMEOUT_SEC",
    "STATUS_ERROR",
    "STATUS_NOT_MODIFIED",
    "STATUS_OK",
    "USER_AGENT",
    "fetch",
    "network_enabled",
]
