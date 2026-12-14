"""Campaign Explorer blueprint — navigable index over ``sessions/``.

Serves the ``/campaign`` page and its JSON API over the read-only
:mod:`modules.session_index` contract. Every route requires an operator
session, every artefact path is resolved through
:meth:`modules.session_index.SessionIndex.resolve_safe` (fail-closed on
traversal), and the file viewer answers ``text/plain`` so loot is never
rendered as markup. The view never writes: actions are left to the
operator shell and the scope guard.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request

from lazyc2.blueprints.session_auth import require_operator_session

campaign_bp = Blueprint("campaign", __name__)

logger = logging.getLogger(__name__)

require_operator_session(campaign_bp)

DEFAULT_QUERY_LIMIT = 100
EXPORT_MAX_EVENTS = 5000
ORACLE_READ_CAP = 2 * 1024 * 1024
_ACCESS_RANK: dict[str, tuple[int, str]] = {
    "lateral": (1, "lateral"),
    "exploit": (2, "exploited"),
    "shell": (3, "owned"),
}
MAX_STREAM_SECONDS_LIMIT = 1800.0
MIN_STREAM_SECONDS = 2.0
STREAM_BATCH = 200
STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}

_stream_clients = 0
_stream_lock = threading.Lock()


def _acquire_stream_slot(limit: int) -> bool:
    """Reserve one SSE client slot.

    Args:
        limit: Maximum concurrent streams.

    Returns:
        True when a slot was reserved.
    """
    global _stream_clients
    with _stream_lock:
        if _stream_clients >= limit:
            return False
        _stream_clients += 1
        return True


def _release_stream_slot() -> None:
    """Release one SSE client slot."""
    global _stream_clients
    with _stream_lock:
        _stream_clients = max(0, _stream_clients - 1)


def _payload_entries() -> list[str]:
    """Return the authorized scope entries from ``payload.json``."""
    try:
        with open("payload.json", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return []
    entries = payload.get("scope")
    if isinstance(entries, list):
        return [str(entry) for entry in entries if str(entry).strip()]
    return []


def _campaign_label() -> str:
    """Return the campaign label shown in the header."""
    try:
        with open("payload.json", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return ""
    return str(payload.get("domain") or payload.get("rhost") or "campaign")


def _index():
    """Build the session index bound to the configured sessions root."""
    from modules.session_index import SessionIndex

    return SessionIndex(current_app.config.get("SESSIONS_DIR", "sessions"))


@campaign_bp.route("/campaign", methods=["GET"])
def campaign_page():
    """Render the Campaign Explorer page."""
    return render_template("campaign.html", campaign=_campaign_label())


@campaign_bp.route("/api/campaign/overview", methods=["GET"])
def api_overview():
    """Return the full campaign snapshot: host cards, frontier, totals."""
    from core.scope_guard import target_in_scope

    entries = _payload_entries()
    data = _index().overview(lambda target: target_in_scope(target, entries))
    data["campaign"] = _campaign_label()
    data["scope"] = {"entries": entries}
    return jsonify(data), 200


@campaign_bp.route("/api/campaign/host/<ip>", methods=["GET"])
def api_host(ip: str):
    """Return one host card plus its artefacts."""
    from core.scope_guard import target_in_scope

    index = _index()
    entries = _payload_entries()
    card = next((c for c in index.host_cards() if c["ip"] == ip), None)
    if card is None:
        return jsonify({"error": "host not found"}), 404
    artifacts = [
        {"rel": a.rel, "kind": a.kind, "size": a.size, "age_seconds": a.age_seconds, "stale": a.stale}
        for a in index.artifacts_for_host(ip)
    ]
    card["in_scope"] = target_in_scope(ip, entries)
    card["artifacts_list"] = artifacts
    return jsonify(card), 200


@campaign_bp.route("/api/campaign/file", methods=["GET"])
def api_file():
    """Serve one artefact as plain text with a hard traversal guard."""
    rel = request.args.get("path", "")
    index = _index()
    try:
        index.resolve_safe(rel)
    except (PermissionError, ValueError):
        abort(403)
    data = index.read(rel)
    if not data.get("exists"):
        abort(404)
    content = data.get("content", "")
    if data.get("binary"):
        content = f"[binary artifact, {data.get('size', 0)} bytes - not rendered]"
    if data.get("truncated"):
        content += "\n[truncated]"
    response = Response(content, mimetype="text/plain")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'"
    return response


@campaign_bp.route("/campaign/timeline", methods=["GET"])
def campaign_timeline_page():
    """Render the replayable campaign timeline."""
    return render_template("campaign_timeline.html", campaign=_campaign_label())


@campaign_bp.route("/api/campaign/search", methods=["GET"])
def api_search():
    """Run a regex search across the indexed artefacts."""
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"error": "q required"}), 400
    result = _index().search(query, max_matches=DEFAULT_QUERY_LIMIT)
    return jsonify(result), 200


def _sessions_dir() -> str:
    """Return the configured sessions root."""
    return str(current_app.config.get("SESSIONS_DIR", "sessions"))


def _campaign_store():
    """Build a spine reader bound to the configured sessions root."""
    from modules.campaign_store import CampaignStore

    return CampaignStore(Path(_sessions_dir()) / "db" / "campaign.db")


def _to_int(value, default: int, low: int = 0, high: int = 2**63 - 1) -> int:
    """Parse one bounded integer, falling back to the default."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(low, min(high, parsed))


def _int_arg(name: str, default: int, low: int = 0, high: int = 2**63 - 1) -> int:
    """Parse one bounded integer query parameter."""
    return _to_int(request.args.get(name, default), default, low, high)


def _float_arg(name: str, default: float, low: float, high: float) -> float:
    """Parse one bounded float query parameter."""
    try:
        value = float(request.args.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _read_session_json(rel: str, cap: int = ORACLE_READ_CAP):
    """Read one JSON artefact confined to the sessions root.

    Args:
        rel: Sessions-relative path.
        cap: Maximum bytes read.

    Returns:
        Parsed JSON, or None when absent, unreadable or oversized-garbage.

    Raises:
        werkzeug.exceptions.Forbidden: When the path escapes the root.
    """
    try:
        resolved = _index().resolve_safe(rel)
    except (PermissionError, ValueError):
        abort(403)
    if not resolved.is_file():
        return None
    try:
        with resolved.open("rb") as handle:
            raw = handle.read(cap)
        return json.loads(raw.decode("utf-8", "replace"))
    except (OSError, json.JSONDecodeError):
        return None


def _filters() -> dict[str, str]:
    """Collect the allowlisted equality filters from the query string."""
    return {
        column: value
        for column in ("host", "task_id", "kind", "phase", "source", "worker", "guard")
        if (value := request.args.get(column, "").strip())
    }


@campaign_bp.route("/api/campaign/events", methods=["GET"])
def api_events():
    """Return spine events with timestamp, sequence and column filters."""
    store = _campaign_store()
    try:
        rows = store.query(
            from_ts=request.args.get("from", type=float),
            to_ts=request.args.get("to", type=float),
            after_seq=_int_arg("after", 0),
            filters=_filters(),
            limit=_int_arg("limit", DEFAULT_QUERY_LIMIT, 1, 5000),
            newest_first=request.args.get("tail", "").strip().lower() in ("1", "true", "yes", "on"),
        )
    except ValueError as exc:
        logger.warning("campaign events query rejected: %s", exc)
        return jsonify({"error": "invalid query parameter"}), 400
    finally:
        store.close()
    return jsonify({"events": rows, "next_seq": rows[-1]["seq"] if rows else _int_arg("after", 0)}), 200


@campaign_bp.route("/api/campaign/export", methods=["GET"])
def api_campaign_export():
    """Export a campaign slice as a downloadable case file.

    Query params: ``format`` (``json`` or ``md``), ``from``, ``to`` and the
    event filters. Rows are already redacted in the spine.
    """
    from modules.campaign_export import EXPORT_FORMATS, render

    fmt = request.args.get("format", "json").strip().lower()
    if fmt not in EXPORT_FORMATS:
        return jsonify({"error": "format must be json or md"}), 400
    filters = _filters()
    store = _campaign_store()
    try:
        rows = store.query(
            from_ts=request.args.get("from", type=float),
            to_ts=request.args.get("to", type=float),
            filters=filters,
            limit=EXPORT_MAX_EVENTS,
        )
    except ValueError as exc:
        logger.warning("campaign events query rejected: %s", exc)
        return jsonify({"error": "invalid query parameter"}), 400
    finally:
        store.close()
    body = render(rows, fmt, filters=filters)
    mimetype = "application/json" if fmt == "json" else "text/markdown"
    filename = f"campaign_case_{int(time.time())}.{fmt}"
    return Response(
        body,
        mimetype=mimetype,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@campaign_bp.route("/api/campaign/stream", methods=["GET"])
def api_stream():
    """Stream campaign events as Server-Sent Events.

    Query params: ``since`` (sequence cursor), ``live`` (0 closes after the
    replay), ``deadline`` (seconds) plus the event filters. The tailer is
    started on demand so a loop launched from any process becomes visible.
    """
    from modules.campaign_stream import event_frames, sse_frame, start_tailer
    from modules.orchestrator_config import campaign_config

    config = campaign_config()
    if not config.get("enabled", True):
        return jsonify({"error": "campaign timeline disabled"}), 404
    if not _acquire_stream_slot(int(config["max_stream_clients"])):
        return jsonify({"error": "too many campaign streams"}), 429
    resume = request.headers.get("Last-Event-ID", "")
    since = _to_int(resume, 0) if resume else _int_arg("since", 0)
    live = request.args.get("live", "1").strip().lower() not in ("0", "false", "no", "off")
    deadline = _float_arg(
        "deadline", float(config["stream_deadline_sec"]), MIN_STREAM_SECONDS, MAX_STREAM_SECONDS_LIMIT
    )
    interval = float(config["tail_interval_sec"])
    filters = _filters()
    try:
        store = _campaign_store()
        if live:
            start_tailer(sessions_dir=_sessions_dir(), interval=interval)
    except Exception:
        _release_stream_slot()
        raise

    def _generate():
        try:
            for name, payload in event_frames(
                store=store,
                since=since,
                filters=filters,
                interval=interval,
                deadline_sec=deadline,
                live=live,
                batch=STREAM_BATCH,
            ):
                seq = payload.get("seq") if isinstance(payload, dict) else None
                yield sse_frame(name, payload, seq=seq if isinstance(seq, int) else None)
        finally:
            store.close()
            _release_stream_slot()

    return Response(_generate(), mimetype="text/event-stream", headers=STREAM_HEADERS)


@campaign_bp.route("/api/campaign/status", methods=["GET"])
def api_campaign_status():
    """Return spine, tailer and sealed-source counters."""
    from modules.campaign_ledger import CampaignLedger
    from modules.campaign_stream import tailer_stats

    store = _campaign_store()
    try:
        stats = store.stats()
    finally:
        store.close()
    sealed = CampaignLedger(_sessions_dir()).sealed_sources()
    return jsonify({"store": stats, "tailer": tailer_stats(), "sealed_sources": sealed}), 200


@campaign_bp.route("/api/campaign/oracle", methods=["GET"])
def api_campaign_oracle():
    """Return the bounded oracle weights that ranked loop actions."""
    from modules.campaign_oracle import summarize

    epsilon = _read_session_json("rl_epsilon.json")
    qvalues = _read_session_json("expert_qvalues.json")
    return jsonify(summarize(qvalues, epsilon)), 200


@campaign_bp.route("/api/campaign/index", methods=["GET"])
def api_campaign_index():
    """Return the cortex manifest, confined to the sessions root."""
    try:
        resolved = _index().resolve_safe("campaign_index.json")
    except (PermissionError, ValueError):
        abort(403)
    if not resolved.is_file():
        return jsonify({"version": 0, "artifacts": []}), 200
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return jsonify({"error": "manifest unreadable"}), 500
    return jsonify(data if isinstance(data, dict) else {}), 200


@campaign_bp.route("/api/campaign/diff", methods=["GET"])
def api_campaign_diff():
    """Return world-diff frames up to a timestamp."""
    store = _campaign_store()
    try:
        frames = store.world_frames(
            until_ts=request.args.get("ts", type=float),
            ip=request.args.get("host", "").strip(),
        )
    finally:
        store.close()
    return jsonify({"frames": frames}), 200


@campaign_bp.route("/api/campaign/graph", methods=["GET"])
def api_campaign_graph():
    """Reconstruct the attack graph at one timestamp from frames and events.

    Surface nodes (host, service) come from the stored world-diff frames;
    successful access events up to the same timestamp recolour the host:
    ``lateral``, ``exploited`` or ``owned`` (shell wins over exploit).
    """
    ts = request.args.get("ts", type=float)
    store = _campaign_store()
    try:
        frames = store.world_frames(until_ts=ts)
        events = store.query(to_ts=ts, limit=EXPORT_MAX_EVENTS)
    finally:
        store.close()
    nodes: dict[str, dict] = {}
    edges: dict[str, dict] = {}
    for frame in frames:
        ip = str(frame.get("ip") or "")
        if not ip:
            continue
        host_id = f"host:{ip}"
        nodes.setdefault(host_id, {"id": host_id, "label": ip, "group": "host", "title": ip})
        kind = str(frame.get("kind") or "")
        after = frame.get("after") if isinstance(frame.get("after"), dict) else {}
        port = int(frame.get("port") or 0)
        if kind == "host_new":
            nodes[host_id]["group"] = "new"
        elif port:
            service = str(after.get("service") or "tcp")
            service_id = f"svc:{ip}:{port}"
            nodes[service_id] = {
                "id": service_id,
                "label": f"{port}/{service}",
                "group": service,
                "title": f"{ip}:{port} {kind}",
            }
            edges[f"{host_id}->{service_id}"] = {
                "from": host_id,
                "to": service_id,
                "label": kind,
            }
    access: dict[str, tuple[int, str]] = {}
    for event in events:
        host = str(event.get("host") or "")
        kind = str(event.get("kind") or "")
        if not host or not event.get("success"):
            continue
        rank, group = _ACCESS_RANK.get(kind, (0, ""))
        if rank and rank > access.get(host, (0, ""))[0]:
            access[host] = (rank, group)
    for host, (_rank, group) in access.items():
        host_id = f"host:{host}"
        nodes.setdefault(host_id, {"id": host_id, "label": host, "group": group, "title": host})
        nodes[host_id]["group"] = group
        nodes[host_id]["title"] = f"{host} ({group})"
    return jsonify({"nodes": list(nodes.values()), "edges": list(edges.values())}), 200


__all__ = ["campaign_bp"]
