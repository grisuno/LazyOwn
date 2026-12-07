"""LLM router policy: error classes, breaker ladder, and stream failover gate.

A transient 429 is not a reason to rotate the chain: retrying the same member
after backoff is cheaper than burning a different provider. Daily quota may
advance the chain. Auth/permission errors are hard. A stream that already
produced a delta can never fail over, because a second provider would duplicate
output.
"""

from __future__ import annotations

import re

QUOTA = "quota"
TRANSIENT = "transient"
HARD = "hard"
EMPTY = "empty"
UNKNOWN = "unknown"

BREAKER_TIERS = (60.0, 300.0, 1800.0)
MAX_ERROR_CHARS = 300


class StreamGuard:
    """Track whether a stream may still fail over.

    Attributes:
        first_delta_seen: True once any output was emitted.
    """

    def __init__(self) -> None:
        """Create a guard with no output seen."""
        self.first_delta_seen = False

    def on_delta(self, text: str = "") -> None:
        """Mark the stream as started when non-empty output arrives.

        Args:
            text: Delta text.
        """
        if str(text or ""):
            self.first_delta_seen = True

    def can_failover(self) -> bool:
        """Return whether another member may still be tried."""
        return not self.first_delta_seen


def classify_error(text: str) -> str:
    """Classify a provider error or empty reply.

    Args:
        text: Error text or reply.

    Returns:
        ``quota``, ``transient``, ``hard``, ``empty`` or ``unknown``.
    """
    body = str(text or "").strip().lower()
    if not body:
        return EMPTY
    if any(mark in body for mark in ("tokens per day", "tpd", "daily quota", "daily limit")):
        return QUOTA
    if any(mark in body for mark in ("401", "402", "403", "404", "unauthorized", "forbidden", "insufficient")):
        return HARD
    if any(mark in body for mark in ("429", "rate limit", "too many requests")):
        return TRANSIENT
    if any(mark in body for mark in ("500", "502", "503", "504", "timeout", "timed out", "connection")):
        return TRANSIENT
    return UNKNOWN


_FAILOVER_CLASSES = {QUOTA, HARD, EMPTY, UNKNOWN}


def should_failover(kind: str) -> bool:
    """Return whether an error class may move to the next member.

    Args:
        kind: Error class.

    Returns:
        True for quota, hard, empty and unknown answers: the member cannot
        serve this turn, so another member is tried. A transient error retries
        the same member instead of rotating the chain.
    """
    return str(kind or "").strip().lower() in _FAILOVER_CLASSES


def breaker_tier(failures: int) -> float:
    """Return the backoff seconds for a failure count.

    Args:
        failures: Consecutive failure count.

    Returns:
        One of 60, 300, 1800 seconds.
    """
    count = max(1, int(failures or 0))
    index = min(count - 1, len(BREAKER_TIERS) - 1)
    return BREAKER_TIERS[index]


def advance_chain(active: int, size: int, kind: str) -> int:
    """Return the next active member index.

    Args:
        active: Current index.
        size: Chain length.
        kind: Error class.

    Returns:
        The next index for quota exhaustion; the current index otherwise.
    """
    if size <= 0 or not should_failover(kind):
        return max(0, int(active or 0))
    return (int(active or 0) + 1) % size


def sanitize_error(text: str, limit: int = MAX_ERROR_CHARS) -> str:
    """Bound an error string for a ledger row or activity line.

    Args:
        text: Raw error.
        limit: Maximum characters.

    Returns:
        Whitespace-collapsed text, truncated.
    """
    body = re.sub(r"\s+", " ", str(text or "")).strip()
    return body[: max(1, int(limit or MAX_ERROR_CHARS))]


def estimate_tokens(text: str) -> int:
    """Return a conservative token estimate.

    Args:
        text: Prompt or completion text.

    Returns:
        At least one token for non-empty text, using three characters per
        token and rounding up.
    """
    body = str(text or "")
    if not body:
        return 0
    return max(1, (len(body) + 2) // 3)
