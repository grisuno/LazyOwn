"""Aggregated dashboard payload builder for the C2 server.

Reads the campaign artefacts under the sessions directory (recent
events, campaign summary, policy facts) and combines them with the live
beacon state. Every artefact degrades independently to an empty value
and a debug log line, so a corrupt or missing file never fails the
dashboard endpoint.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RECENT_EVENTS_LIMIT = 20
EVENTS_FILENAME = "events.jsonl"
CAMPAIGN_FILENAME = "campaign.json"
FACTS_FILENAME = "policy_facts.json"


def _read_json(path: Path) -> dict:
    """Read one JSON object file, degrading to ``{}``.

    Args:
        path: File to read.

    Returns:
        The parsed dict, or an empty dict when missing, unreadable or
        not a JSON object.
    """
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(errors="replace"))
    except (OSError, ValueError) as exc:
        logger.debug("dashboard: cannot read %s: %s", path.name, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _read_recent_events(path: Path, limit: int = RECENT_EVENTS_LIMIT) -> list[dict]:
    """Read the newest JSONL events, skipping malformed lines.

    Args:
        path: JSONL event log.
        limit: Maximum number of trailing lines considered.

    Returns:
        The parsed event dicts in file order.
    """
    if not path.exists():
        return []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError as exc:
        logger.debug("dashboard: cannot read %s: %s", path.name, exc)
        return []
    events: list[dict] = []
    for line in lines[-limit:]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            events.append(record)
    return events


def _facts_by_host(raw: Any) -> dict:
    """Summarize the policy fact store per host.

    Args:
        raw: Parsed ``policy_facts.json`` content.

    Returns:
        ``{host: {services, credentials, vulnerabilities, paths, os_hint}}``.
    """
    if not isinstance(raw, dict):
        return {}
    summary: dict[str, dict] = {}
    for host, data in raw.items():
        if not isinstance(data, dict):
            continue
        summary[str(host)] = {
            "services": len(data.get("services", {}) or {}),
            "credentials": len(data.get("credentials", []) or []),
            "vulnerabilities": len(data.get("vulnerabilities", []) or []),
            "paths": len(data.get("paths", []) or []),
            "os_hint": data.get("os_hint", ""),
        }
    return summary


def _killchain_snapshot() -> dict:
    """Return the kill-chain progress snapshot, degrading to ``{}``."""
    try:
        from modules.killchain import KillChain

        return KillChain.snapshot()
    except Exception as exc:
        logger.debug("dashboard: killchain snapshot unavailable: %s", exc)
        return {}


def build_dashboard(sessions_dir: str | Path, connected_clients: Any, results: Any) -> dict:
    """Build the aggregated dashboard payload.

    Args:
        sessions_dir: Campaign sessions directory.
        connected_clients: Live connected beacon ids.
        results: Beacon result store mapping client id to its record.

    Returns:
        A JSON-ready dict with beacon, campaign, event and fact data.
    """
    sessions_path = Path(sessions_dir)
    results = results if isinstance(results, dict) else {}
    return {
        "beacon_count": len([key for key, value in results.items() if isinstance(value, dict)]),
        "active_beacons": list(results.keys()),
        "connected_clients": list(connected_clients or []),
        "recent_events": _read_recent_events(sessions_path / EVENTS_FILENAME),
        "campaign": _read_json(sessions_path / CAMPAIGN_FILENAME),
        "facts_by_host": _facts_by_host(_read_json(sessions_path / FACTS_FILENAME)),
        "killchain": _killchain_snapshot(),
    }
