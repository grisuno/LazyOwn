"""Graph and intel API blueprint for the C2 server.

Serves the fused intel graph, the attack-surface graph, the world-model
graph and their circular/spherical bundle payloads, plus the per-task
loop exploration graph.

Every graph payload follows one pipeline: build -> layout -> summary ->
settings -> analytics. Each stage degrades independently so a missing
artefact can never fail the whole endpoint, and the shared helpers keep
the six routes free of copy-pasted try/except blocks.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from flask import Blueprint, current_app, jsonify, request
from flask_login import login_required

from lazyc2.extensions.decoy import decoy_response
from lazyc2.security.auth import requires_auth_or_session

graphs_bp = Blueprint("graphs", __name__)

logger = logging.getLogger(__name__)

_LAYOUTS = frozenset({"force", "cluster", "radial", "dag", "circular", "spherical"})
_LEGACY_LAYOUTS = {"force2d": "force", "force3d": "force"}
_EMPTY_GRAPH: dict[str, Any] = {"nodes": [], "edges": [], "stats": {}}
_EMPTY_BUNDLE: dict[str, Any] = {"nodes": [], "groups": [], "edges": []}


def _sessions_dir() -> str:
    """Return the resolved sessions directory from the app config."""
    return str(current_app.config.get("SESSIONS_DIR", "sessions"))


def _requested_layout() -> str:
    """Return the sanitized ``layout`` query parameter."""
    layout = (request.args.get("layout", "force") or "force").lower()
    layout = _LEGACY_LAYOUTS.get(layout, layout)
    return layout if layout in _LAYOUTS else "force"


def _stage(label: str, call: Callable[[], Any], fallback: Any) -> Any:
    """Run one payload stage, degrading to ``fallback`` on any error.

    Args:
        label: Stage name used in the debug log line.
        call: Zero-argument callable producing the stage value.
        fallback: Value returned when the stage raises.

    Returns:
        The stage result, or ``fallback``.
    """
    try:
        return call()
    except Exception as exc:
        logger.debug("%s failed: %s", label, type(exc).__name__)
        return fallback


def _graph_payload(build_graph: Callable[[str], dict], summary: Callable[[dict, str], dict] | None) -> dict:
    """Compose one graph payload through the shared pipeline.

    Args:
        build_graph: Builder taking the sessions directory.
        summary: Optional summary writer refreshed on every request.

    Returns:
        The graph dict enriched with ``settings`` and ``analytics``.
    """
    from modules.intel_fusion import assign_layout, build_analytics, page_settings

    sessions_dir = _sessions_dir()
    graph = _stage("graph build", lambda: build_graph(sessions_dir), dict(_EMPTY_GRAPH))
    graph = _stage("layout", lambda: assign_layout(graph, _requested_layout()), graph)
    if summary is not None:
        graph["intel"] = _stage("summary", lambda: summary(graph, sessions_dir), {})
    graph["settings"] = _stage("settings", lambda: page_settings(graph), {})
    graph["analytics"] = _stage("analytics", lambda: build_analytics(graph, graph.get("intel", {})), {})
    return graph


def _bundle_payload(build_graph: Callable[[str], dict]) -> dict:
    """Compose one circular/spherical bundle payload.

    Args:
        build_graph: Builder taking the sessions directory.

    Returns:
        ``{"bundle": ..., "settings": ...}`` for the bundle templates.
    """
    from modules.intel_fusion import build_bundle_payload, bundle_settings

    graph = _stage("graph build", lambda: build_graph(_sessions_dir()), dict(_EMPTY_GRAPH))
    return {
        "bundle": _stage("bundle", lambda: build_bundle_payload(graph), dict(_EMPTY_BUNDLE)),
        "settings": _stage("settings", lambda: bundle_settings(graph), {}),
    }


@graphs_bp.route("/api/intel_graph")
@login_required
def api_intel_graph():
    """Return the fused C2-centred intel graph with precomputed layout.

    Query param ``layout`` selects ``force`` (default, physics runs
    client-side), ``cluster``, ``radial``, ``dag``, ``circular`` or
    ``spherical`` (server-side positions). Legacy ``force2d``/``force3d``
    map to ``force``. Every request refreshes
    ``sessions/intel_summary.json`` so the loop planner scores probes from
    current campaign state.

    Returns:
        JSON with ``nodes``, ``edges``, ``stats``, ``settings`` and
        ``analytics`` keys.
    """
    response = decoy_response()
    if response:
        return response
    from modules.intel_fusion import build_intel_graph, write_summary

    return jsonify(_graph_payload(build_intel_graph, write_summary))


@graphs_bp.route("/api/attack_graph")
@login_required
def api_attack_graph():
    """Return the fused C2-centred attack-surface graph.

    Merges live surface scans (C2, implants, hosts, ports, services) with
    campaign intel (objectives, findings, tasks, log mentions). Accepts
    the same ``layout`` values as ``/api/intel_graph`` and refreshes
    ``sessions/intel_summary.json`` on every request.

    Returns:
        JSON with ``nodes``, ``edges``, ``stats``, ``settings`` and
        ``analytics`` keys.
    """
    response = decoy_response()
    if response:
        return response
    from modules.attack_surface3d import build_attack_graph, refresh_summary

    return jsonify(_graph_payload(build_attack_graph, refresh_summary))


@graphs_bp.route("/api/world_graph")
@login_required
def api_world_graph():
    """Return the world-model graph, including fused BloodHound objects.

    Accepts the same ``layout`` values as ``/api/intel_graph``. The graph
    omits loop tasks, objectives and session-log noise; it keeps hosts,
    services, findings, CVE context and every ingested BloodHound
    collection.

    Returns:
        JSON with ``nodes``, ``edges``, ``stats``, ``world``,
        ``bloodhound``, ``settings`` and ``analytics`` keys.
    """
    response = decoy_response()
    if response:
        return response
    from modules.world_graph import build_world_graph

    return jsonify(_graph_payload(build_world_graph, None))


@graphs_bp.route("/api/intel_bundle")
@login_required
def api_intel_bundle():
    """Return the circular/spherical bundle payload of the intel graph.

    Returns:
        JSON with ``bundle`` (nodes, groups, edges) and ``settings`` keys
        consumed by ``intel_bundle.html``.
    """
    response = decoy_response()
    if response:
        return response
    from modules.intel_fusion import build_intel_graph

    return jsonify(_bundle_payload(build_intel_graph))


@graphs_bp.route("/api/attack_bundle")
@login_required
def api_attack_bundle():
    """Return the circular/spherical bundle payload of the attack surface.

    Returns:
        JSON with ``bundle`` (nodes, groups, edges) and ``settings`` keys
        consumed by ``attack_bundle.html``.
    """
    response = decoy_response()
    if response:
        return response
    from modules.attack_surface3d import build_attack_graph

    return jsonify(_bundle_payload(build_attack_graph))


@graphs_bp.route("/api/loop_graph")
@login_required
def api_loop_graph():
    """Return one loop task as ForceGraph-ready nodes/links plus context.

    Query param ``task`` (required). Nodes carry exploration kind/state
    and asset kind/value; links keep exploration kinds plus ``anchors``
    edges into assets. ``context`` holds hubs, islands and suggested next
    probes computed from the same topology the planner ranks on.

    Returns:
        JSON with ``nodes``, ``links`` and ``context`` keys.
    """
    response = decoy_response()
    if response:
        return response
    from modules.lazy_loop import LazyLoopEngine

    task_id = (request.args.get("task", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    try:
        engine = LazyLoopEngine()
        graph = engine.loop_graph(task_id)
        graph["context"] = engine.graph_context(task_id)
    except Exception as exc:
        logger.debug("loop graph failed: %s", type(exc).__name__)
        return jsonify({"error": "graph unavailable"}), 404
    return jsonify(graph)


@graphs_bp.route("/surface_live")
@requires_auth_or_session
def surface_live():
    """Render the live attack-surface graph page.

    Returns:
        The decoy response for unauthorized origins, otherwise the
        ``surface_live.html`` template that polls ``/api/surface_live``.
    """
    response = decoy_response()
    if response:
        return response
    from flask import render_template

    return render_template("surface_live.html")


@graphs_bp.route("/api/surface_live")
@requires_auth_or_session
def api_surface_live():
    """Return the live attack-surface graph derived from the world model.

    Reads the world model on every request so the topology reflects
    current campaign state, then projects it to a vis-network payload
    via :func:`modules.live_surface.build_live_graph`.

    Returns:
        A JSON object with ``nodes``, ``edges`` and ``stats`` keys. A
        missing or unreadable world model yields an empty but
        well-formed graph.
    """
    response = decoy_response()
    if response:
        return response
    from modules.live_surface import build_live_graph
    from modules.world_model import read_state_dict

    world = read_state_dict(str(Path(_sessions_dir()) / "world_model.json"))
    return jsonify(build_live_graph(world))


@graphs_bp.route("/data")
@requires_auth_or_session
def get_data():
    """Refresh the scan data file and return it as JSON.

    Returns:
        The parsed attack-surface data, or a 500 when it cannot be
        loaded.
    """
    process_scans = current_app.config.get("LAZYOWN_PROCESS_SCANS")
    if callable(process_scans):
        process_scans()
    loader = current_app.config.get("LAZYOWN_LOAD_DATA")
    data = loader() if callable(loader) else None
    if not data:
        return jsonify({"error": "No se pudo cargar data.json"}), 500
    return jsonify(data)


__all__ = ["graphs_bp"]
