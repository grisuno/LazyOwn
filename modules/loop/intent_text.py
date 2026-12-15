"""Canonical intent text forms shared by dedupe and hypothesis matching.

One normalisation contract for every consumer: the plain comparison form keeps
digits (two different hosts stay different), while the direction fingerprint
collapses every digit run so ``probe 10.0.0.5`` and ``probe 10.0.0.6`` compare
as the same direction. Callers that use the fingerprint must also compare the
bound assets or lineage before refusing work.
"""

from __future__ import annotations

import re

_DIGITS = re.compile(r"\d+")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_intent(text: str) -> str:
    """Return the lowercase alphanumeric comparison form of an intent.

    Args:
        text: Raw intent summary.

    Returns:
        Lowercase words separated by single spaces.
    """
    return _NON_ALNUM.sub(" ", str(text or "").lower()).strip()


def direction_fingerprint(text: str) -> str:
    """Return the target-insensitive direction fingerprint.

    Args:
        text: Raw intent summary.

    Returns:
        Normalised text with every digit run replaced by ``#``.
    """
    return _DIGITS.sub("#", normalize_intent(text))
