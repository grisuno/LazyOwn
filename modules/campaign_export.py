"""Render a campaign slice as a portable case file.

The timeline is meant to be handed over: an analyst reads the Markdown,
a tool consumes the JSON. Both renderers only see spine rows, whose
commands are already redacted and whose output is a digest reference, so an
export can never reintroduce a secret the spine dropped.

Design contract:
    - Pure functions: rows in, text out; no I/O and no clock reads when the
      caller injects ``generated_at``.
    - Bounded: the caller limits the rows and the command section.
    - Markdown-safe: pipes and newlines are escaped per cell.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from typing import Any

EXPORT_VERSION = 1
EXPORT_FORMATS: tuple[str, ...] = ("json", "md")
MAX_COMMAND_LINES = 200


def _generated_at(value: float | None) -> float:
    """Return the injected timestamp or the wall clock."""
    return float(value) if value is not None else time.time()


def _iso(ts: float) -> str:
    """Render one epoch timestamp as a UTC ISO string."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def _cell(value: Any, limit: int = 120) -> str:
    """Escape one Markdown table cell."""
    text = " ".join(str(value or "").split()).replace("|", "\\|")
    return text[:limit]


def render_json(
    rows: Iterable[Mapping[str, Any]],
    *,
    filters: Mapping[str, str] | None = None,
    generated_at: float | None = None,
) -> str:
    """Render the slice as a JSON envelope.

    Args:
        rows: Spine events.
        filters: Applied filters for provenance.
        generated_at: Timestamp override.

    Returns:
        Pretty JSON text.
    """
    payload = {
        "version": EXPORT_VERSION,
        "generated_at": _generated_at(generated_at),
        "filters": dict(filters or {}),
        "events": [dict(row) for row in rows],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def render_markdown(
    rows: Iterable[Mapping[str, Any]],
    *,
    filters: Mapping[str, str] | None = None,
    generated_at: float | None = None,
) -> str:
    """Render the slice as an analyst case file.

    Args:
        rows: Spine events.
        filters: Applied filters for provenance.
        generated_at: Timestamp override.

    Returns:
        Markdown document.
    """
    events = [dict(row) for row in rows]
    stamp = _generated_at(generated_at)
    lines = [
        "# Campaign case file",
        "",
        f"- generated: {_iso(stamp)}",
        f"- events: {len(events)}",
    ]
    if filters:
        lines.append(f"- filters: `{json.dumps(dict(filters), sort_keys=True)}`")
    lines += [
        "",
        "| time | host | task | kind | guard | title |",
        "|---|---|---|---|---|---|",
    ]
    for row in events:
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                _iso(float(row.get("ts") or 0.0)),
                _cell(row.get("host")),
                _cell(row.get("task_id")),
                _cell(row.get("kind")),
                _cell(row.get("guard")),
                _cell(row.get("title")),
            )
        )
    commands = [row for row in events if row.get("command")][:MAX_COMMAND_LINES]
    if commands:
        lines += ["", "## Commands", ""]
        for row in commands:
            command = " ".join(str(row.get("command") or "").split())
            lines.append(f"- `{_iso(float(row.get('ts') or 0.0))}` {row.get('host') or '-'}: `{command}`")
    return "\n".join(lines) + "\n"


def render(
    rows: Iterable[Mapping[str, Any]],
    fmt: str,
    *,
    filters: Mapping[str, str] | None = None,
    generated_at: float | None = None,
) -> str:
    """Dispatch to the requested renderer.

    Args:
        rows: Spine events.
        fmt: ``json`` or ``md``.
        filters: Applied filters.
        generated_at: Timestamp override.

    Returns:
        Rendered text.

    Raises:
        ValueError: For an unsupported format.
    """
    key = str(fmt or "").strip().lower()
    if key == "json":
        return render_json(rows, filters=filters, generated_at=generated_at)
    if key == "md":
        return render_markdown(rows, filters=filters, generated_at=generated_at)
    raise ValueError(f"unsupported export format: {fmt}")


__all__ = ["EXPORT_FORMATS", "EXPORT_VERSION", "render", "render_json", "render_markdown"]
