"""Stable-prefix ordering for cacheable system prompts.

Providers cache the longest matching prompt prefix. Putting the blocks that
are stable across sibling workers first and the per-intent tail last keeps the
cacheable prefix large without changing any block's text. The helper returns
both segments separately so telemetry can attribute them.
"""

from __future__ import annotations

SEPARATOR = "\n"


def order_segments(stable: list[str], dynamic: list[str]) -> tuple[str, str, str]:
    """Order prompt segments for prefix caching.

    Args:
        stable: Blocks shared by every run of the task.
        dynamic: Blocks that change per intent or round.

    Returns:
        ``(static_text, dynamic_text, joined_text)``. Empty segments are
        dropped and the joined text is always the static text followed by the
        dynamic text.
    """
    static_text = SEPARATOR.join(part for part in stable if str(part or "").strip())
    dynamic_text = SEPARATOR.join(part for part in dynamic if str(part or "").strip())
    return static_text, dynamic_text, SEPARATOR.join(part for part in (static_text, dynamic_text) if part)


def shared_prefix(left: str, right: str) -> int:
    """Return the character length of the common prefix of two prompts.

    Args:
        left: First prompt.
        right: Second prompt.

    Returns:
        Length in characters of the shared leading text.
    """
    limit = min(len(left), len(right))
    index = 0
    while index < limit and left[index] == right[index]:
        index += 1
    return index
