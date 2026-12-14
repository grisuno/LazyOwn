"""URL validation for network-only fetches.

:func:`core.safe_exec.validate_url` is deliberately strict because its URLs
are interpolated into shell command lines. Feed endpoints are fetched by
urllib (no shell) and legitimately carry query strings
(``?recursive=1``), so they need the weaker, fetch-specific check: http(s)
scheme, a host, and no whitespace or control characters.
"""

from __future__ import annotations

import urllib.parse

_ALLOWED_SCHEMES = ("http", "https")
_FORBIDDEN_CHARS = frozenset("\x00\r\n\t ")


def validate_fetch_url(url: str) -> str:
    """Validate a URL that will only be fetched, never shell-interpolated.

    Args:
        url: Candidate URL.

    Returns:
        The stripped, validated URL.

    Raises:
        ValueError: When the URL is empty, not http(s), has no host or
            carries whitespace/control characters.
    """
    text = str(url or "").strip()
    if not text:
        raise ValueError("URL must not be empty")
    if any(char in _FORBIDDEN_CHARS for char in text):
        raise ValueError(f"URL contains whitespace or control characters: {text[:80]}")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise ValueError(f"URL scheme must be http or https, got: {parsed.scheme}")
    if not parsed.netloc:
        raise ValueError("URL must have a valid hostname")
    return text


__all__ = ["validate_fetch_url"]
