"""Small text helpers shared by the C2 monolith and its package modules.

The C2 monolith (``lazyc2.py``) and the package modules under ``lazyc2/``
must resolve the same helpers regardless of which one Python imports as
``lazyc2``. Keeping the implementations here, importable by both, removes
the ambiguity: the monolith re-exports these names and the package
imports them directly.
"""

from __future__ import annotations

import re

_JSON_FENCE_RE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)


def clean_json(text: str) -> str:
    """Extract the JSON content between ``\\`\\`\\`json`` fences.

    Args:
        text: Raw model or operator text that may embed a fenced block.

    Returns:
        The stripped JSON body, or an empty string when no fenced block
        is present.
    """
    match = _JSON_FENCE_RE.search(str(text or ""))
    if match:
        return match.group(1).strip()
    return ""


__all__ = ["clean_json"]
