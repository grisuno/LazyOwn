"""Stable fingerprint of the C2 source tree served by a running process.

``lazyc2.py`` advertises its startup fingerprint in the unauthenticated
``/health`` response header. The autostart helper compares it with the
fingerprint of the files on disk, so a stale C2 process (one started
before a protocol or credential-handling fix) is restarted instead of
silently serving old behavior to the handoff.

The cached value is computed once at import time; a running C2 therefore
keeps reporting the code it actually loaded even when the checkout is
edited afterwards. Callers that want the current disk value use
:func:`compute_build_id`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_HEADER = "X-LazyOwn-C2-Build"
BUILD_FILES = (
    "lazyc2.py",
    "lazyc2/blueprints/beacon_creator.py",
    "lazyc2/blueprints/loop_console.py",
    "lazyc2/blueprints/loop_agents.py",
    "lazyc2/beacons/service.py",
    "modules/lazybeacon_server.py",
    "modules/beacon_protocol.py",
    "templates/_loop_nav.html",
    "templates/loop_agents.html",
    "templates/loop_prompts.html",
)


def compute_build_id() -> str:
    """Hash the C2 source files currently on disk.

    Returns:
        Short SHA-256 hex digest; missing files contribute an empty
        sentinel so a partial checkout never raises.
    """
    digest = hashlib.sha256()
    for relative in BUILD_FILES:
        path = ROOT / relative
        try:
            data = path.read_bytes()
        except OSError:
            data = b""
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest()[:16]


_BUILD_ID = compute_build_id()


def build_id() -> str:
    """Return the fingerprint captured when this module was imported.

    Returns:
        Startup fingerprint for the running process.
    """
    return _BUILD_ID


def reset_build_id() -> str:
    """Recompute and cache the fingerprint (test seam).

    Returns:
        The newly cached fingerprint.
    """
    global _BUILD_ID
    _BUILD_ID = compute_build_id()
    return _BUILD_ID


__all__ = ["BUILD_FILES", "BUILD_HEADER", "build_id", "compute_build_id", "reset_build_id"]
