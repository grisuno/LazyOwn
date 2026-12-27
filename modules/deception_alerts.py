"""Deception alert backbone: every trigger is a possible live intrusion.

One contract for escalating the three deception layers (honeytokens,
perimeter decoys, tarpits) into an operator-visible signal the moment
they fire: a honeytoken file touched, a scanner served by a decoy port
or a crawler entering the maze is by definition a possible intrusion in
progress, because no legitimate user or process ever interacts with
them.

Alerts fan out to (in order, every sink failure-swallowed): the local
JSONL ledger ``sessions/deception_alerts.jsonl``, the autonomous-loop
worker message board (kind ``alert``, so every operator pane and the
loop planner see it), the configured C2 operator channels
(telegram/discord/slack — transport-only, fail soft) and the console.
A per-(layer, source, peer) cooldown collapses bursts into counters so
a tarpit crawler cannot flood the operator.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from core.console import print_error

BASE_DIR = Path(__file__).resolve().parent.parent
ALERTS_PATH = BASE_DIR / "sessions" / "deception_alerts.jsonl"

LAYERS = ("honeytoken", "decoy", "tarpit")
SEVERITIES = ("info", "medium", "high", "critical")

DEFAULT_COOLDOWN_SEC = 60.0
DEFAULT_GLOBAL_ALERTS_PER_MINUTE = 20

_SEVERITY_ORDER = {name: index for index, name in enumerate(SEVERITIES)}

_LOCK = threading.Lock()
_LAST_SEEN: dict[str, float] = {}
_STATE: dict[str, Any] = {"counters": {}, "emitted": []}


def config() -> dict[str, Any]:
    """Return the resolved deception-alert settings.

    Precedence: module fallback < YAML profile ``deception`` < payload
    ``orchestrator.deception``.

    Returns:
        Mapping with ``enabled``, ``cooldown_sec`` and
        ``notify_channels`` (list of C2 channel names).
    """
    try:
        from modules.orchestrator_config import deception_config

        return deception_config()
    except Exception:
        return {"enabled": True, "cooldown_sec": DEFAULT_COOLDOWN_SEC, "notify_channels": []}


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    """Append one alert row through the shared rotating ledger.

    Args:
        path: Ledger path.
        row: Alert mapping.
    """
    from modules.ledger import append_row

    append_row(path, row)


def read_alerts(limit: int = 50, layer: str = "") -> list[dict[str, Any]]:
    """Return the most recent alerts, newest first.

    Args:
        limit: Maximum rows returned.
        layer: Optional layer filter (``honeytoken|decoy|tarpit``).

    Returns:
        Alert mappings (may be empty when the ledger does not exist).
    """
    from modules.ledger import read_rows

    rows = read_rows(ALERTS_PATH, limit=limit)
    if layer:
        rows = [row for row in rows if row.get("layer") == layer]
    return rows


def _board_post(body: str) -> None:
    """Post one alert to the loop worker message board (best effort)."""
    try:
        from modules.loop.event_store import shared_store

        shared_store().post_message("", "deception", "alert", body)
    except Exception:
        pass


def _channels_post(text: str, channels: list[str]) -> None:
    """Post one alert to the configured operator channels (fail soft).

    Args:
        text: Alert line.
        channels: Channel names (telegram/discord/slack); unknown or
            unconfigured channels are skipped silently.
    """
    try:
        from modules.c2_channels.registry import create_channel

        for name in channels:
            try:
                channel = create_channel(str(name))
                if channel is None:
                    continue
                channel.send(text)
            except Exception:
                continue
    except Exception:
        pass


def _cooldown_key(layer: str, source: str, peer: str) -> str:
    """Build the burst-dedup key for one trigger."""
    return f"{layer}|{source}|{peer}"


def emit_alert(
    layer: str,
    source: str,
    peer: str = "",
    detail: str = "",
    severity: str = "high",
) -> bool:
    """Escalate one deception trigger as a possible live intrusion.

    Never raises: a broken sink degrades to the console message. A
    repeated (layer, source, peer) trigger inside the cooldown window
    increments a burst counter on the original row's successor note
    instead of writing a fresh alert row.

    Args:
        layer: One of :data:`LAYERS` (``honeytoken``, ``decoy``,
            ``tarpit``).
        source: What fired (planted file path, served port/path, ...).
        peer: Source IP of the interaction, when known.
        detail: Short human-readable context.
        severity: One of :data:`SEVERITIES` (honeytoken defaults to
            ``high`` from the callers).

    Returns:
        True when a NEW alert row was written (False for a collapsed
        burst counter or a suppressed layer).
    """
    cfg = config()
    if not bool(cfg.get("enabled", True)):
        return False
    severity = severity if severity in _SEVERITY_ORDER else "high"
    layer = str(layer or "decoy")
    source = str(source or "?")[:160]
    peer = str(peer or "?")[:64]
    detail = str(detail or "")[:240]
    cooldown = DEFAULT_COOLDOWN_SEC
    try:
        cooldown = max(1.0, float(cfg.get("cooldown_sec", DEFAULT_COOLDOWN_SEC) or DEFAULT_COOLDOWN_SEC))
    except (TypeError, ValueError):
        pass
    now = time.time()
    key = _cooldown_key(layer, source, peer)
    with _LOCK:
        last = _LAST_SEEN.get(key, 0.0)
        if now - last < cooldown:
            _STATE["counters"][key] = int(_STATE["counters"].get(key, 0)) + 1
            return False
        # Global rate cap on top of the per-peer cooldown: a crawler with
        # rotating IPs never trips the per-(layer, source, peer) cooldown,
        # so without this the operator channel gets one alert per IP.
        cap = DEFAULT_GLOBAL_ALERTS_PER_MINUTE
        try:
            cap = max(
                1,
                int(cfg.get("alerts_per_minute", DEFAULT_GLOBAL_ALERTS_PER_MINUTE) or DEFAULT_GLOBAL_ALERTS_PER_MINUTE),
            )
        except (TypeError, ValueError):
            pass
        recent = [stamp for stamp in _STATE["emitted"] if now - stamp < 60.0]
        if len(recent) >= cap:
            _STATE["counters"][key] = int(_STATE["counters"].get(key, 0)) + 1
            return False
        _LAST_SEEN[key] = now
        _STATE["emitted"] = recent + [now]
        if len(_LAST_SEEN) > 512:
            oldest = sorted(_LAST_SEEN.items(), key=lambda item: item[1])[:256]
            for stale_key, _stamp in oldest:
                _LAST_SEEN.pop(stale_key, None)
                _STATE["counters"].pop(stale_key, None)
    row = {
        "ts": now,
        "layer": layer,
        "source": source,
        "peer": peer,
        "detail": detail,
        "severity": severity,
        "message": "possible intrusion in progress: deception layer triggered",
    }
    _append_jsonl(ALERTS_PATH, row)
    line = f"[{layer.upper()}][{severity}] possible intrusion in progress: {source} (peer={peer}) {detail}".strip()
    print_error(line)
    _board_post(line)
    channels = cfg.get("notify_channels") or []
    if isinstance(channels, (list, tuple)):
        _channels_post(line, [str(name) for name in channels if str(name)])
    try:
        from modules import notification_hub

        notification_hub.dispatch_event(
            "deception_alert",
            f"{layer} trigger: {source}",
            f"peer={peer} {detail}".strip(),
            severity=severity,
            task_id="",
            asset_ids=[peer] if peer and peer != "?" else [],
        )
    except Exception:
        pass
    return True


def burst_count(layer: str, source: str, peer: str) -> int:
    """Return the collapsed burst counter for one trigger key.

    Args:
        layer: Deception layer name.
        source: Trigger source.
        peer: Peer IP.

    Returns:
        How many triggers were collapsed since the last emitted row.
    """
    with _LOCK:
        return int(_STATE["counters"].get(_cooldown_key(layer, source, peer), 0))


def reset_state() -> None:
    """Clear in-memory cooldown state (test seam)."""
    with _LOCK:
        _LAST_SEEN.clear()
        _STATE["counters"].clear()
