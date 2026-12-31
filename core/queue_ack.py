"""Shared beacon-queue acknowledgement matching.

Both the C2 beacon store and the LazyBeacon server acknowledge a queued
command when the beacon echoes it. The matching rule (exact command first,
then the unique ``"<command> "`` prefix for BOF/embedded payload suffixes)
lives here once so the two queues cannot drift.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def ack_index(queue: Sequence[object], command: object, *, command_id: str = "") -> int:
    """Return the index of the queued command to acknowledge, or ``-1``.

    Args:
        queue: Queued entries (command strings, or mappings with ``id`` and
            ``command``/``text`` for id-based acknowledgement).
        command: Command text echoed by the beacon.
        command_id: Optional stable command id; when present, a dict entry
            carrying that id is matched first (follow-up ack by id).

    Returns:
        Index into ``queue`` or ``-1`` when nothing matches.
    """
    items = list(queue or [])
    wanted_id = str(command_id or "").strip()
    if wanted_id:
        for pos, item in enumerate(items):
            if isinstance(item, Mapping) and str(item.get("id", "") or "") == wanted_id:
                return pos
    text = str(command or "")
    if not text:
        return -1
    for pos, item in enumerate(items):
        value = str(item.get("command", item.get("text", "")) if isinstance(item, Mapping) else item)
        if value == text:
            return pos
    prefix = f"{text} "
    for pos, item in enumerate(items):
        value = str(item.get("command", item.get("text", "")) if isinstance(item, Mapping) else item)
        if value.startswith(prefix):
            return pos
    return -1


def remove_acked(
    queue: Sequence[object], command: object, *, command_id: str = ""
) -> tuple[list[object], object | None]:
    """Return ``(remaining, removed_item)`` for one acknowledgement."""
    items = list(queue or [])
    index = ack_index(items, command, command_id=command_id)
    if index < 0:
        return items, None
    removed = items.pop(index)
    return items, removed


__all__ = ["ack_index", "remove_acked"]
