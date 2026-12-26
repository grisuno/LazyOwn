"""Bounded read-only LLM navigation over the campaign SQLite/SQL stores.

The always-injected compact world-model block is the summary; this tool is
the drill-down. Planners, workers, triggered specialists and future swarm
members can ask for hosts, services, vulnerabilities, credentials, engine
events, the campaign timeline, cron jobs, triggers or session artefacts
without loading everything into every prompt.

Contract: read-only, parameterized, bounded (row and character caps), no
secret values unless ``orchestrator.lazymode.creds_in_prompt`` is enabled,
and never raises into a tool call.
"""

from __future__ import annotations

import re
from typing import Any

SOURCES = (
    "all",
    "world",
    "hosts",
    "services",
    "vulns",
    "creds",
    "events",
    "campaign",
    "cron",
    "triggers",
    "sessions",
)
MAX_TOKENS = 8
MAX_LINES = 40
MAX_OUTPUT_CHARS = 6000
MAX_SCAN_ROWS = 200
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.:/@-]{2,}")
_SECTION_BY_SOURCE = {
    "world": "",
    "hosts": "hosts",
    "services": "services",
    "vulns": "vulns",
    "creds": "creds",
}


def _tokens(query: str) -> list[str]:
    """Extract lowercase search tokens from the query."""
    seen: list[str] = []
    for token in _TOKEN_RE.findall(str(query or "").lower()):
        if token not in seen:
            seen.append(token)
        if len(seen) >= MAX_TOKENS:
            break
    return seen


def _matches(text: str, tokens: list[str]) -> bool:
    """Return whether every token appears in the text."""
    if not tokens:
        return True
    haystack = str(text or "").lower()
    return all(token in haystack for token in tokens)


def _clip(value: Any, limit: int = 240) -> str:
    """Return a single-line bounded string."""
    text = " ".join(str(value if value is not None else "").split())
    return text[:limit]


def _world_lines(section: str, target: str) -> list[str]:
    """Return compact world-model lines for one section (or all)."""
    try:
        from modules import world_model_compact

        state = world_model_compact.load_state()
        if not state:
            return []
        sections = world_model_compact.build_sections(
            state,
            target=target,
            sessions_dir=None,
            include_artifacts=False,
        )
        wanted = _SECTION_BY_SOURCE.get(section, "")
        lines: list[str] = []
        header = world_model_compact.header_line(state, target)
        if not wanted:
            lines.append(header)
        for name, rows in sections:
            if wanted and name != wanted:
                continue
            lines.append(f"[{name}]")
            lines.extend(rows[:MAX_LINES])
        return lines
    except Exception:
        return []


def _event_lines(target: str) -> list[str]:
    """Return recent engine event lines from SQLite."""
    try:
        from modules import campaign_events

        rows = campaign_events.recent_events(limit=MAX_SCAN_ROWS)
    except Exception:
        return []
    lines: list[str] = []
    for row in rows:
        if target and str(target).lower() not in (
            str(row.get("host", "")) + " " + str(row.get("target", ""))
        ).lower():
            continue
        meta = row.get("metadata") or {}
        bits = [
            f"event#{row.get('id', 0)}",
            f"kind={row.get('kind', '')}",
            f"sev={row.get('severity', '')}",
            f"success={str(bool(row.get('success'))).lower()}",
        ]
        for key in ("chain", "step_id", "status", "gym_id", "scenario", "fallback_failed"):
            if meta.get(key) not in (None, "", False):
                bits.append(f"{key}={meta[key]}")
        bits.append(str(row.get("title", "") or "")[:120])
        lines.append(" ".join(bits))
    return lines


def _campaign_lines(target: str) -> list[str]:
    """Return recent campaign timeline event lines from campaign.db."""
    try:
        from modules.campaign_store import CampaignStore

        filters = {"host": target} if target else None
        rows = CampaignStore().query(newest_first=True, limit=MAX_SCAN_ROWS, filters=filters)
    except Exception:
        return []
    lines: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            row = dict(row)
        lines.append(
            " ".join(
                part
                for part in (
                    f"seq={row.get('seq', '')}",
                    f"ts={row.get('ts', '')}",
                    f"kind={row.get('kind', '')}",
                    f"host={row.get('host', '')}",
                    f"task={row.get('task_id', '')}",
                    f"{str(row.get('title', '') or row.get('text', ''))[:160]}",
                )
                if part.strip()
            )
        )
    return lines


def _cron_lines() -> list[str]:
    """Return campaign cron job lines."""
    try:
        from modules import campaign_cron

        lines: list[str] = []
        for job in campaign_cron.list_jobs():
            payload = job.get("payload") or {}
            detail = str(payload.get("command", "") or payload.get("chain", "") or payload.get("goal", ""))
            lines.append(
                f"cron {job['name']} kind={job['kind']} schedule={job['schedule']} "
                f"enabled={job['enabled']} next={job['next_run']:.0f} last={job['last_status']} :: "
                f"{_clip(detail, 160)}"
            )
        return lines
    except Exception:
        return []


def _trigger_lines() -> list[str]:
    """Return trigger rows and campaign event catalog lines."""
    lines: list[str] = []
    try:
        from modules import campaign_events

        for event in campaign_events.list_events():
            row = event.get("match") or {}
            lines.append(
                f"catalog_event {event['id']} kind={event['kind']} enabled={event['enabled']} "
                f"severity={event['severity']} match={row} agent={event['trigger'].get('agent', '')}"
            )
    except Exception:
        pass
    try:
        from modules.loop_triggers import TriggerStore

        for item in TriggerStore("").list():
            lines.append(
                f"trigger #{item.get('id', 0)} kind={item.get('kind', '')} arg={item.get('arg', '')} "
                f"enabled={item.get('enabled', False)} agent={item.get('agent', '')} message={_clip(item.get('message', ''), 100)}"
            )
    except Exception:
        pass
    return lines


def _session_lines(target: str) -> list[str]:
    """Return session artefact lines (names and sizes only)."""
    try:
        from modules import world_model_compact

        return [
            f"artifact {rel} bytes={size}"
            for rel, size in world_model_compact.session_artifacts(limit=MAX_SCAN_ROWS)
        ]
    except Exception:
        return []


def _source_lines(source: str, target: str) -> list[str]:
    """Gather candidate lines for one source name."""
    if source in _SECTION_BY_SOURCE:
        return _world_lines(source, target)
    getters = {
        "events": lambda: _event_lines(target),
        "campaign": lambda: _campaign_lines(target),
        "cron": _cron_lines,
        "triggers": _trigger_lines,
        "sessions": lambda: _session_lines(target),
    }
    getter = getters.get(source)
    return getter() if getter else []


def _query_store(
    query_text: str = "",
    *,
    source: str = "all",
    target: str = "",
    limit: int = 10,
) -> str:
    """Search the campaign stores and return bounded prompt-ready text.

    Args:
        query_text: Keyword filter; empty returns an overview.
        source: One of :data:`SOURCES`.
        target: Optional target host filter.
        limit: Maximum result lines (clamped 1..40).

    Returns:
        Compact text block; empty results render as a short no-match line.
    """
    source_key = str(source or "all").strip().lower()
    if source_key not in SOURCES:
        return f"[campaign_query] unknown source {source_key!r}; use one of {', '.join(SOURCES)}"
    tokens = _tokens(query_text)
    cap = max(1, min(MAX_LINES, int(limit or 10)))
    host = _clip(target, 80)
    candidates: list[str] = []
    if source_key == "all":
        groups = ("world", "events", "campaign", "cron", "triggers", "sessions")
        per_source = max(2, cap // len(groups))
        for name in groups:
            lines = _source_lines(name, host)
            if tokens:
                lines = [line for line in lines if _matches(line, tokens)]
            candidates.extend(lines[:per_source])
    else:
        candidates.extend(_source_lines(source_key, host))
        if tokens:
            candidates = [line for line in candidates if _matches(line, tokens)]
    lines: list[str] = []
    for line in candidates:
        if line not in lines:
            lines.append(line)
        if len(lines) >= cap:
            break
    header = f"[campaign_query source={source_key} target={host or '-'} query={_clip(query_text, 80) or '-'}]"
    if not lines:
        return f"{header}\nno matching records"
    body = "\n".join(lines)
    text = header + "\n" + body
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS]
    return text


def query(
    query_text: str = "",
    *,
    source: str = "all",
    target: str = "",
    limit: int = 10,
) -> str:
    """Search the campaign stores through the safe implementation."""
    return _query_store(query_text, source=source, target=target, limit=limit)


def tool(query: str = "", source: str = "all", target: str = "", limit: int = 10) -> str:
    """LLM tool entry point: keyword-compatible alias of :func:`query`."""
    return _query_store(query, source=source, target=target, limit=limit)


__all__ = ["SOURCES", "query", "tool"]
