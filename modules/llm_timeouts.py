"""Bounded HTTP timeouts for LLM providers.

Separates the pre-header stall budget from the per-chunk stream idle budget so
a slow local model can stream for minutes while a stalled endpoint fails fast
into the pool failover instead of holding a worker lane open. Environment
variables accept plain seconds or duration suffixes (``ms``, ``s``, ``m``, ``h``)
and are clamped to a sane ceiling; invalid values fall back to defaults.

Environment:
    ``LAZYOWN_LLM_CONNECT_TIMEOUT``: TCP connect budget (default 10s).
    ``LAZYOWN_LLM_RESPONSE_HEADER_TIMEOUT``: response-header wait (default 300s).
    ``LAZYOWN_LLM_STREAM_IDLE_TIMEOUT``: silence between stream reads (default 180s).
"""

from __future__ import annotations

import math
import os
from typing import Any

DEFAULT_CONNECT_TIMEOUT_SEC = 10.0
DEFAULT_RESPONSE_HEADER_TIMEOUT_SEC = 300.0
DEFAULT_STREAM_IDLE_TIMEOUT_SEC = 180.0
MAX_TIMEOUT_SEC = 86400.0

ENV_CONNECT_TIMEOUT = "LAZYOWN_LLM_CONNECT_TIMEOUT"
ENV_RESPONSE_HEADER_TIMEOUT = "LAZYOWN_LLM_RESPONSE_HEADER_TIMEOUT"
ENV_STREAM_IDLE_TIMEOUT = "LAZYOWN_LLM_STREAM_IDLE_TIMEOUT"

_UNIT_SECONDS = {
    "ms": 0.001,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
}


def parse_duration(raw: Any, fallback: float) -> float:
    """Parse a duration value, falling back on invalid or non-positive input.

    Args:
        raw: Environment string or numeric value; supports ``ms``/``s``/``m``/``h``
            suffixes in addition to plain seconds.
        fallback: Positive default returned when ``raw`` is unusable.

    Returns:
        Positive seconds clamped to :data:`MAX_TIMEOUT_SEC`.
    """
    default = _clamp(fallback, MAX_TIMEOUT_SEC) if _valid_float(fallback) and float(fallback) > 0 else 1.0
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if not text:
        return default
    unit = "s"
    for suffix in ("ms", "s", "m", "h"):
        if text.endswith(suffix):
            unit = suffix
            text = text[: -len(suffix)].strip()
            break
    try:
        value = float(text)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    return _clamp(value * _UNIT_SECONDS[unit], MAX_TIMEOUT_SEC)


def _valid_float(value: Any) -> bool:
    """Return whether value is a finite positive number."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def _clamp(value: float, maximum: float) -> float:
    """Clamp a positive value to maximum."""
    return float(max(1e-3, min(float(value), float(maximum))))


def _env_timeout(name: str, fallback: float) -> float:
    """Read one duration env variable with fallback."""
    return parse_duration(os.environ.get(name), fallback)


def connect_timeout() -> float:
    """Return the TCP connect timeout in seconds."""
    return _env_timeout(ENV_CONNECT_TIMEOUT, DEFAULT_CONNECT_TIMEOUT_SEC)


def response_header_timeout() -> float:
    """Return the pre-response-header stall timeout in seconds."""
    return _env_timeout(ENV_RESPONSE_HEADER_TIMEOUT, DEFAULT_RESPONSE_HEADER_TIMEOUT_SEC)


def stream_idle_timeout() -> float:
    """Return the per-read stream idle timeout in seconds."""
    return _env_timeout(ENV_STREAM_IDLE_TIMEOUT, DEFAULT_STREAM_IDLE_TIMEOUT_SEC)


def request_timeout() -> tuple[float, float]:
    """Return a ``requests`` ``(connect, read)`` timeout tuple.

    The read slot doubles as the response-header wait: ``requests`` arms it
    while waiting for headers, then applies the same budget to body reads. For
    streaming calls, follow up with :func:`apply_stream_idle_timeout` once the
    response headers arrive so active chunks can reset the idle budget.
    """
    return (connect_timeout(), response_header_timeout())


def _candidate_sockets(response: Any):
    """Yield socket-like objects reachable through a requests response."""
    seen: set[int] = set()
    raw = getattr(response, "raw", None)
    roots = [
        response,
        raw,
        getattr(raw, "_fp", None),
        getattr(raw, "_connection", None),
        getattr(raw, "_connection", None) and getattr(raw._connection, "sock", None),
        getattr(raw, "_socket", None),
    ]
    fp = getattr(raw, "_fp", None)
    fp_fp = getattr(fp, "fp", None)
    roots.extend(
        [
            fp,
            fp_fp,
            getattr(fp_fp, "raw", None),
            getattr(getattr(fp_fp, "raw", None), "_sock", None),
        ]
    )
    for root in roots:
        if root is None:
            continue
        for obj in (root, getattr(root, "_sock", None), getattr(root, "sock", None)):
            if obj is None or id(obj) in seen:
                continue
            seen.add(id(obj))
            if callable(getattr(obj, "settimeout", None)):
                yield obj


def apply_stream_idle_timeout(response: Any, timeout: float | None = None) -> bool:
    """Set the underlying stream socket timeout to the idle budget.

    Args:
        response: Streaming HTTP response object (``requests``/``urllib3``).
        timeout: Override seconds; defaults to :func:`stream_idle_timeout`.

    Returns:
        True when at least one socket accepted the new timeout.
    """
    limit = stream_idle_timeout() if timeout is None else parse_duration(timeout, stream_idle_timeout())
    applied = False
    try:
        for sock in _candidate_sockets(response):
            try:
                sock.settimeout(float(limit))
                applied = True
            except Exception:
                continue
    except Exception:
        return applied
    return applied


def timeout_summary() -> dict[str, float]:
    """Return the resolved timeout settings for status surfaces."""
    return {
        "connect_sec": connect_timeout(),
        "response_header_sec": response_header_timeout(),
        "stream_idle_sec": stream_idle_timeout(),
    }


__all__ = [
    "DEFAULT_CONNECT_TIMEOUT_SEC",
    "DEFAULT_RESPONSE_HEADER_TIMEOUT_SEC",
    "DEFAULT_STREAM_IDLE_TIMEOUT_SEC",
    "ENV_CONNECT_TIMEOUT",
    "ENV_RESPONSE_HEADER_TIMEOUT",
    "ENV_STREAM_IDLE_TIMEOUT",
    "MAX_TIMEOUT_SEC",
    "apply_stream_idle_timeout",
    "connect_timeout",
    "parse_duration",
    "request_timeout",
    "response_header_timeout",
    "stream_idle_timeout",
    "timeout_summary",
]
