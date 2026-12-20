"""Implant stage-file catalogue for the unauthenticated delivery route.

Single source of truth for the files the C2 may serve through
``/s/<filename>`` without an operator session: the fixed implant stage
names and the extension allowlist. The operator-controlled short URL
registry can additionally expose registered files.

This module holds data only; containment and sanitisation live in the
``/s/<filename>`` view.
"""

from __future__ import annotations

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({"txt", "enc", "exe", "sh"})

IMPLANT_STAGE_FILES: frozenset[str] = frozenset(
    {
        "stub",
        "stub.exe",
        "r",
        "beacon_windows.enc",
        "beacon_linux.enc",
        "blacksandbeacon",
        "blacksandbeacon_config",
        "docker_escape.sh",
        "payload.bin",
        "payload.ps1",
        "exploit.exe",
        "RTCore64.sys",
        "blister.sys",
        "beacon.exe",
        "loader.exe",
        "loader2.exe",
        "loader3.exe",
        "loader4.exe",
        "mrhyde.so",
        "mrhyde.c",
        "mrhyde_install.sh",
    }
)

__all__ = ["ALLOWED_EXTENSIONS", "IMPLANT_STAGE_FILES"]
