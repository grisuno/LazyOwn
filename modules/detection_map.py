"""Single mapping from an offensive capability to its detection artifact.

The capability-honesty doctrine (``docs/capability-matrix.md``) requires
every offensive capability to publish detection content next to its
implementation. This module owns the capability -> artifact mapping so a
vector, a chain step and the matrix all point at the same file instead of
each inventing its own label.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from modules.autonomous_exploit_engine import ExploitCandidate

DETECTION_DIR = "docs/detection"

CAPABILITY_DETECTIONS: dict[str, str] = {
    "linux_bof": f"{DETECTION_DIR}/bof_in_memory.yar",
    "sleep_obfuscation": f"{DETECTION_DIR}/sleep_obfuscation.yar",
    "diskless_staging": f"{DETECTION_DIR}/diskless_memfd.yar",
    "ja3_profile": f"{DETECTION_DIR}/c2_beaconing.sigma.yml",
    "socks_pivot": f"{DETECTION_DIR}/socks_tunnel.sigma.yml",
    "exploitation": f"{DETECTION_DIR}/exploitation_attempt.sigma.yml",
}

_COMMAND_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("bof:", "linux_bof"),
    ("runelf", "linux_bof"),
    ("memfd", "diskless_staging"),
    ("fexecve", "diskless_staging"),
    ("socks", "socks_pivot"),
    ("chisel", "socks_pivot"),
    ("ligolo", "socks_pivot"),
    ("ja3", "ja3_profile"),
    ("sleep", "sleep_obfuscation"),
)


def detection_for(capability: str) -> str:
    """Return the detection artifact path for a capability key.

    Args:
        capability: Capability key from :data:`CAPABILITY_DETECTIONS`.

    Returns:
        Repo-relative artifact path, or an empty string when unmapped.
    """
    return CAPABILITY_DETECTIONS.get(str(capability or ""), "")


def detection_for_command(command: str) -> str:
    """Return the detection artifact most relevant to a rendered command.

    Args:
        command: Command line about to run.

    Returns:
        Repo-relative artifact path; the generic exploitation rule when no
        capability keyword matches.
    """
    text = str(command or "").lower()
    for keyword, capability in _COMMAND_KEYWORDS:
        if keyword in text:
            return detection_for(capability)
    return detection_for("exploitation")


def detection_for_vector(candidate: ExploitCandidate) -> str:
    """Return the detection artifact for one ranked exploit vector.

    Args:
        candidate: Ranked exploit candidate.

    Returns:
        Repo-relative artifact path (generic exploitation rule today).
    """
    strategy = f"{getattr(candidate, 'strategy', '')} {getattr(candidate, 'service', '')}".lower()
    if "socks" in strategy or "pivot" in strategy:
        return detection_for("socks_pivot")
    return detection_for("exploitation")


__all__ = [
    "CAPABILITY_DETECTIONS",
    "DETECTION_DIR",
    "detection_for",
    "detection_for_command",
    "detection_for_vector",
]
