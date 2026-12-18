"""Explicit finding verification with POE levels and verbatim evidence quotes.

Ports the ARTEX S1 receipt rule: a finding is ``verified`` only when proof/
verification bodies exist, the declared proof-of-exploitation level is at
least L3, and every supplied quote appears verbatim (whitespace-normalized)
in at least one proof body. Anything weaker stays ``unverified``; missing
proof bodies are ``blocked``; no declaration is ``not_assessed``.
"""

from __future__ import annotations

from collections.abc import Iterable

from modules.loop.evidence import extract_quote, normalize_ws

VERIFIED = "verified"
UNVERIFIED = "unverified"
BLOCKED = "blocked"
NOT_ASSESSED = "not_assessed"
STATUSES = (VERIFIED, UNVERIFIED, BLOCKED, NOT_ASSESSED)
MIN_POE_LEVEL = 3
MIN_QUOTE_CHARS = 8


def _bodies(values: Iterable[object]) -> list[str]:
    return [normalize_ws(str(value or "")) for value in values if str(value or "").strip()]


def derive_fields(
    poe_level: int = 0,
    quotes: Iterable[str] | None = None,
    bodies: Iterable[object] | None = None,
    *,
    default_level: int = MIN_POE_LEVEL,
) -> tuple[int, list[str]]:
    """Derive POE level and verbatim evidence quotes from proof bodies.

    Args:
        poe_level: Model-supplied POE level (0 means derive).
        quotes: Model-supplied quotes (empty means derive).
        bodies: Proof/summary bodies to extract a verbatim quote from.
        default_level: Level used when the caller omitted it.

    Returns:
        ``(poe_level, quotes)`` ready for :func:`assess`.
    """
    level = max(0, min(4, int(poe_level or 0))) or max(0, min(4, int(default_level or MIN_POE_LEVEL)))
    clean = [str(item).strip() for item in (quotes or []) if str(item or "").strip()]
    if not clean:
        for body in bodies or []:
            raw = str(body or "")
            quote = extract_quote(raw)
            if not quote:
                normalized = normalize_ws(raw)
                if len(normalized) >= MIN_QUOTE_CHARS:
                    quote = normalized[:200].strip()
            if quote and len(normalize_ws(quote)) >= MIN_QUOTE_CHARS:
                clean = [quote]
                break
    return level, clean


def assess(
    poe_level: int = 0,
    quotes: Iterable[str] | None = None,
    proof_bodies: Iterable[object] | None = None,
    *,
    non_text: bool = False,
) -> dict:
    """Compute verification status for one finding.

    Args:
        poe_level: Declared proof-of-exploitation level 0-4.
        quotes: Exact evidence quotes copied from proof bodies.
        proof_bodies: Bound proof/verification response bodies or outputs.
        non_text: True when a bound body is binary/non-text and cannot verify.

    Returns:
        Mapping with ``status``, ``note``, ``checked_quotes``, ``missing_quotes``
        and ``poe_level``.
    """
    try:
        level = max(0, min(4, int(poe_level or 0)))
    except (TypeError, ValueError):
        level = 0
    raw_quotes = [str(item or "").strip() for item in (quotes or []) if str(item or "").strip()]
    bodies = _bodies(proof_bodies or [])
    out = {"status": NOT_ASSESSED, "note": "", "checked_quotes": [], "missing_quotes": [], "poe_level": level}
    if not raw_quotes and level == 0:
        out["note"] = "no verification declaration"
        return out
    if non_text:
        out["status"] = BLOCKED
        out["note"] = "bound evidence is binary/non-text and cannot verify quotes"
        return out
    if not bodies:
        out["status"] = BLOCKED
        out["note"] = "no proof traffic or output bound"
        return out
    if level < MIN_POE_LEVEL:
        out["status"] = UNVERIFIED
        out["note"] = f"POE L{level} below L{MIN_POE_LEVEL}"
        return out
    usable = [quote for quote in raw_quotes if len(normalize_ws(quote)) >= MIN_QUOTE_CHARS]
    if not usable:
        out["status"] = UNVERIFIED
        out["note"] = "no evidence quotes of sufficient length"
        return out
    joined = "\n".join(bodies)
    checked: list[str] = []
    missing: list[str] = []
    for quote in usable:
        needle = normalize_ws(quote)
        if needle and needle in joined:
            checked.append(quote[:160])
        else:
            missing.append(quote[:160])
    out["checked_quotes"] = checked
    out["missing_quotes"] = missing
    if missing:
        out["status"] = UNVERIFIED
        out["note"] = f"{len(missing)} of {len(usable)} quote(s) not found verbatim in proof"
    else:
        out["status"] = VERIFIED
        out["note"] = f"POE L{level} with {len(checked)} verbatim quote(s)"
    return out


def attach(meta: dict, verdict: dict) -> dict:
    """Attach a verification verdict to finding metadata."""
    meta["poe_level"] = int(verdict.get("poe_level", 0) or 0)
    meta["verification"] = str(verdict.get("status", NOT_ASSESSED))
    meta["verification_note"] = str(verdict.get("note", ""))[:300]
    meta["evidence_quotes"] = list(verdict.get("checked_quotes", []) or [])
    return meta


__all__ = [
    "BLOCKED",
    "derive_fields",
    "MIN_POE_LEVEL",
    "MIN_QUOTE_CHARS",
    "NOT_ASSESSED",
    "STATUSES",
    "UNVERIFIED",
    "VERIFIED",
    "assess",
    "attach",
]
