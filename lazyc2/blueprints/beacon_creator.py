"""Beacon creation and unified-protocol API blueprint for the C2 Flask app.

Modernizes the Flask beacon-creation surface for every catalogue family
(Go Linux/Windows/macOS, Windows C beacon, BlackSandBeacon, CompressLoader
and the fileless variant) plus the LazyBeacon/2 hybrid post-quantum
handshake endpoint. Catalogue selection comes from
``config/beaconing.yaml``; creation delegates to
:mod:`modules.beacon_creator`, so the web UI and CLI share one contract.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

from flask import Blueprint, Response, current_app, jsonify, render_template, request

from lazyc2.security.auth import requires_auth_or_session
from lazyc2.security.csrf_flow import csrf_guard

_log = logging.getLogger("lazyc2.beacon_creator")

beacon_creator_bp = Blueprint("beacon_creator", __name__)


def _json_body() -> dict[str, Any]:
    """Return the request JSON mapping (empty when malformed)."""
    data = request.get_json(silent=True)
    return dict(data) if isinstance(data, dict) else {}


@beacon_creator_bp.route("/beacons", methods=["GET"])
@requires_auth_or_session
def beacon_creator_page():
    """Render the YAML-driven beacon creation console."""
    from modules.beacon_creator import catalog_view

    try:
        catalog = catalog_view()
    except Exception as exc:
        _log.warning("beacon console catalogue failed: %s", exc)
        catalog = {"beacons": [], "orchestrator": {}}
    try:
        payload = current_app.config.get("LAZYOWN_LOAD_PAYLOAD", lambda: {})() or {}
    except Exception:
        payload = {}
    defaults = {
        "lhost": str(payload.get("lhost", "127.0.0.1") or "127.0.0.1"),
        "c2_port": int(payload.get("c2_port", 4444) or 4444),
        "http_port": int(payload.get("http_port", 8080) or 8080),
    }
    return render_template("beacon_creator.html", catalog=catalog, defaults=defaults)


@beacon_creator_bp.route("/api/beacons/catalog", methods=["GET"])
@requires_auth_or_session
def api_beacon_catalog():
    """Return the YAML-driven beacon catalogue and protocol contract."""
    from modules.beacon_creator import catalog_view

    try:
        return jsonify(catalog_view()), 200
    except Exception as exc:
        _log.warning("beacon catalogue read failed: %s", exc)
        return jsonify({"error": "beacon catalogue unavailable"}), 500


@beacon_creator_bp.route("/api/beacons/create", methods=["POST"])
@requires_auth_or_session
@csrf_guard
def api_beacon_create():
    """Create one beacon descriptor (build plan, one-liner, runtime config).

    Body accepts ``beacon_id`` (or ``family`` + ``platform``), optional
    ``client_id``, ``lhost``, ``c2_port``, ``http_port`` and timing
    overrides. Legacy crypto requests are rejected with 400.
    """
    from modules.beacon_creator import BeaconCreationError, create_beacon

    body = _json_body()
    if not body:
        return jsonify({"error": "JSON body required"}), 400
    try:
        descriptor = create_beacon(body, sessions_dir=current_app.config.get("SESSIONS_DIR"))
    except BeaconCreationError as exc:
        _log.info("beacon creation rejected: %s", exc)
        return jsonify({"error": "invalid beacon request"}), 400
    except Exception as exc:
        _log.warning("beacon creation failed: %s", exc)
        return jsonify({"error": "beacon creation failed"}), 500
    return jsonify(descriptor), 201


@beacon_creator_bp.route("/api/beacons/created", methods=["GET"])
@requires_auth_or_session
def api_beacon_created_list():
    """Return persisted beacon creation descriptors (newest first)."""
    from modules.beacon_creator import list_descriptors

    sessions_dir = current_app.config.get("SESSIONS_DIR")
    try:
        return jsonify({"descriptors": list_descriptors(sessions_dir)}), 200
    except Exception as exc:
        _log.warning("beacon descriptor listing failed: %s", exc)
        return jsonify({"error": "beacon descriptor listing failed"}), 500


@beacon_creator_bp.route("/api/beacons/created/<path:name>", methods=["GET"])
@requires_auth_or_session
def api_beacon_created_get(name):
    """Download one persisted beacon descriptor by filename."""
    from modules.beacon_creator import load_descriptor

    descriptor = load_descriptor(name, current_app.config.get("SESSIONS_DIR"))
    if descriptor is None:
        return jsonify({"error": "descriptor not found"}), 404
    return jsonify(descriptor), 200


@beacon_creator_bp.route("/api/beacons/created/<path:name>", methods=["DELETE"])
@requires_auth_or_session
@csrf_guard
def api_beacon_created_delete(name):
    """Delete one persisted beacon descriptor by filename."""
    from modules.beacon_creator import delete_descriptor

    if not delete_descriptor(name, current_app.config.get("SESSIONS_DIR")):
        return jsonify({"error": "descriptor not found"}), 404
    return jsonify({"deleted": True}), 200


@beacon_creator_bp.route("/api/beacon/handshake", methods=["POST"])
def api_beacon_handshake():
    """Negotiate a LazyBeacon/2 hybrid X25519 + ML-KEM-768 session.

    Request body is the raw client hello JSON (or its base64). Response
    carries the public server reply and an opaque session id; session keys
    never leave the C2 process.
    """
    from modules.beacon_protocol import ProtocolError, respond_handshake
    from modules.lazybeacon_server import server_identity_for_config

    raw = request.get_data(cache=False) or b""
    if not raw:
        return jsonify({"error": "handshake body required"}), 400
    if len(raw) > 8192:
        return jsonify({"error": "handshake body too large"}), 400
    candidate: bytes = raw
    text = raw.decode("utf-8", errors="ignore").strip()
    if text and not text.startswith("{"):
        try:
            candidate = base64.b64decode(text, validate=True)
        except Exception:
            candidate = raw
    try:
        identity = server_identity_for_config(current_app.config)
        reply, keys = respond_handshake(candidate, identity)
    except ProtocolError as exc:
        _log.info("beacon handshake rejected: %s", exc)
        return jsonify({"error": "invalid handshake"}), 400
    from modules.lazybeacon_server import encode_handshake_response, state_from_config

    state = state_from_config(current_app.config)
    client_id = str(request.headers.get("X-LazyBeacon-Client", "") or "").strip()
    session_id = state.create_session(keys, client_id=client_id)
    return jsonify(encode_handshake_response(reply, session_id)), 200


@beacon_creator_bp.route("/api/lazybeacon/poll/<client_id>", methods=["GET"])
def api_lazybeacon_poll(client_id):
    """Serve one sealed LazyBeacon/2 command frame to a beacon."""
    from modules.beacon_protocol import ProtocolError
    from modules.lazybeacon_server import peek_command, state_from_config

    session_id = str(request.headers.get("X-LazyBeacon-Session", "") or "").strip()
    if not session_id:
        return jsonify({"error": "beacon session required"}), 401
    state = state_from_config(current_app.config)
    if state.keys_for(session_id) is None:
        return jsonify({"error": "unknown or expired beacon session"}), 401
    if not state.bind_client(session_id, client_id):
        return jsonify({"error": "session client mismatch"}), 403
    pending = ""
    hook = current_app.config.get("LAZYOWN_BEACON_POLL_HOOK")
    if callable(hook):
        try:
            pending = str(hook(client_id) or "")
        except Exception:
            _log.debug("beacon poll hook failed", exc_info=True)
            pending = ""
    command = pending or peek_command(current_app.config, client_id)
    try:
        frame = state.seal_to_beacon(session_id, command.encode("utf-8"))
    except ProtocolError as exc:
        _log.info("beacon poll framing rejected: %s", exc)
        return jsonify({"error": "invalid beacon session"}), 400
    return Response(frame, mimetype="application/octet-stream")


@beacon_creator_bp.route("/api/lazybeacon/report/<client_id>", methods=["POST"])
def api_lazybeacon_report(client_id):
    """Open one sealed LazyBeacon/2 report frame and record it."""
    from modules.beacon_protocol import ProtocolError
    from modules.lazybeacon_server import accept_report, state_from_config

    session_id = str(request.headers.get("X-LazyBeacon-Session", "") or "").strip()
    if not session_id:
        return jsonify({"error": "beacon session required"}), 401
    state = state_from_config(current_app.config)
    if state.keys_for(session_id) is None:
        return jsonify({"error": "unknown or expired beacon session"}), 401
    if not state.bind_client(session_id, client_id):
        return jsonify({"error": "session client mismatch"}), 403
    raw = request.get_data(cache=False) or b""
    if not raw:
        return jsonify({"error": "report frame required"}), 400
    try:
        plaintext = state.open_from_beacon(session_id, raw)
        payload = json.loads(plaintext.decode("utf-8"))
    except (ProtocolError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _log.info("beacon report rejected: %s", exc)
        return jsonify({"error": "invalid report"}), 400
    if not isinstance(payload, dict):
        return jsonify({"error": "report must be a JSON object"}), 400
    if not accept_report(current_app.config, client_id, payload):
        return jsonify({"error": "report could not be stored"}), 500
    return jsonify({"ok": True, "protocol": "lazybeacon/2"}), 200


def init_beacon_creator_bp(app, limiter=None, limit: str = "60 per minute") -> None:
    """Apply rate limits to the beacon creation and handshake routes."""
    if limiter is None or app is None or not limit:
        return
    applied = app.extensions.setdefault("lazyown_limited_endpoints", set())
    for name in (
        "api_beacon_catalog",
        "api_beacon_create",
        "api_beacon_created_list",
        "api_beacon_created_get",
        "api_beacon_created_delete",
        "api_beacon_handshake",
        "api_lazybeacon_poll",
        "api_lazybeacon_report",
    ):
        endpoint = f"beacon_creator.{name}"
        view = app.view_functions.get(endpoint)
        if view is None or endpoint in applied:
            continue
        app.view_functions[endpoint] = limiter.limit(limit)(view)
        applied.add(endpoint)


__all__ = ["beacon_creator_bp", "init_beacon_creator_bp"]
