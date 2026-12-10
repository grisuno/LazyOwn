"""Shared target-platform vocabulary.

One definition of the MITRE platform names used by addon registration,
exploration scoring and capability proofs, so a new platform is added in a
single place instead of every consumer's private frozenset.
"""

from __future__ import annotations

MITRE_PLATFORMS: frozenset[str] = frozenset(
    {
        "linux",
        "windows",
        "macos",
        "network",
        "containers",
        "saas",
        "iaas",
    }
)

ANY_OS: str = "any"

ALLOWED_OS_VALUES: frozenset[str] = MITRE_PLATFORMS | {ANY_OS}

OS_ID_TO_PLATFORM: dict[int, str] = {
    1: "linux",
    2: "windows",
    3: "macos",
}

__all__ = ["ALLOWED_OS_VALUES", "ANY_OS", "MITRE_PLATFORMS", "OS_ID_TO_PLATFORM"]
