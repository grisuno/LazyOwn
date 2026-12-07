"""Finding flow primitives: identity, evidence version, retest and deepen.

A finding node id and a human finding id are different keys. Evidence is
versioned by content so a retest can bind to exactly what was reported, and a
non-reproduced verdict can never be promoted by a later path that forgets the
triage state.
"""

from __future__ import annotations

import hashlib

RETESTABLE_STATUSES = frozenset(
    {"pending", "in_progress", "inconclusive", "confirmed", "identified", "verified"}
)
NON_RETESTABLE_STATUSES = frozenset(
    {"false_positive", "duplicate", "ignored", "reproduced", "resolved", "risk_accepted", "fixed"}
)


def evidence_version(evidence: str) -> str:
    """Return the content version of an evidence blob.

    Args:
        evidence: Captured evidence text.

    Returns:
        Short SHA-256 hex digest; empty evidence returns an empty string.
    """
    body = str(evidence or "").strip()
    if not body:
        return ""
    return hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()[:16]


def finding_identity(node_id: int, finding_id: str = "") -> dict:
    """Return the two finding keys used across surfaces.

    Args:
        node_id: Exploration graph node id.
        finding_id: Stable operator-facing id.

    Returns:
        ``{"finding_id", "finding_node_id"}``.
    """
    return {
        "finding_id": str(finding_id or f"F{int(node_id):05d}"),
        "finding_node_id": int(node_id),
    }


def retest_allowed(status: str) -> bool:
    """Return whether a finding may be retested.

    Only terminal negatives and already-decided dispositions block a
    retest; every other status (including ``inconclusive`` and unknown
    values) stays retestable, so a transient environment failure never
    locks a finding out of later replay. The two sets name the known
    statuses explicitly and the default is fail-open, matching the rest
    of the loop's gates.

    Args:
        status: Current triage status.

    Returns:
        False for terminal negatives and decided dispositions; True
        otherwise (including empty or unknown status values).
    """
    key = str(status or "").strip().lower()
    if key in NON_RETESTABLE_STATUSES:
        return False
    if key in RETESTABLE_STATUSES:
        return True
    return True


def verdict_to_status(verdict: str) -> str:
    """Map a retest verdict to a finding status.

    Args:
        verdict: ``reproduced``, ``not_reproduced`` or ``inconclusive``.

    Returns:
        The triage status: reproduced or identified.
    """
    return "reproduced" if str(verdict or "").strip().lower() == "reproduced" else "identified"


def deepen_prompt(finding_text: str, evidence: str = "") -> str:
    """Return the deepen instruction for a confirmed finding.

    Args:
        finding_text: Finding summary.
        evidence: Captured evidence.

    Returns:
        A bounded prompt asking for impact expansion, not a new unrelated test.
    """
    return (
        "Deepen this confirmed finding into concrete impact. Stay on the same "
        "vulnerability and asset; do not start an unrelated test.\n"
        f"Finding: {str(finding_text or '')[:500]}\n"
        f"Evidence: {str(evidence or '')[:800]}"
    )
