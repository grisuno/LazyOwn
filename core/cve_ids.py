"""Canonical CVE identifier pattern.

One home for the CVE-id grammar so feed parsers, stock matching and intel
lookups agree on what a CVE id is. The pattern accepts the 4+ digit sequence
CVE sources use (``CVE-2021-44228``, ``CVE-2024-123456``) case-insensitively.
"""

from __future__ import annotations

import re

CVE_PATTERN = r"CVE-\d{4}-\d{4,7}"
CVE_RE = re.compile(CVE_PATTERN, re.IGNORECASE)
_CVE_FULL_RE = re.compile(rf"^{CVE_PATTERN}$", re.IGNORECASE)


def normalize_cve(value: str) -> str:
    """Return one CVE id upper-cased, or '' when it is not a CVE id.

    Args:
        value: Candidate identifier (``cve-2021-44228``).

    Returns:
        ``CVE-2021-44228`` when valid, else ''.
    """
    text = str(value or "").strip()
    return text.upper() if _CVE_FULL_RE.match(text) else ""


def is_cve_id(value: str) -> bool:
    """Report whether a value is exactly one CVE id.

    Args:
        value: Candidate identifier.

    Returns:
        True for a well-formed CVE id.
    """
    return bool(normalize_cve(value))


def extract_cve_ids(text: str) -> list[str]:
    """Extract unique CVE ids from free text, order preserved.

    Args:
        text: Arbitrary text (``"CVE-2021-44228;OSVDB-1"``).

    Returns:
        Upper-case CVE ids without duplicates.
    """
    out: list[str] = []
    seen: set[str] = set()
    for match in CVE_RE.findall(str(text or "")):
        cve = match.upper()
        if cve not in seen:
            seen.add(cve)
            out.append(cve)
    return out


__all__ = ["CVE_PATTERN", "CVE_RE", "extract_cve_ids", "is_cve_id", "normalize_cve"]
