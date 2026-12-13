"""Emulation blueprint — operations, TTP coverage and planner over HTTP.

Read/administrate the adversarial-emulation subsystem from the C2. Every
route delegates to :mod:`modules.emulation.facade`, the same facade the
cmd2 command set and the auto_loop selector use, so the web surface can
never drift from the CLI.

Registered under no prefix by :func:`lazyc2.app_factory.create_app`.
"""

from __future__ import annotations

import json
import logging

from flask import Blueprint, Response, jsonify

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.extensions.decoy import decoy_response
from lazyc2.security.csrf_flow import csrf_guard

emulation_bp = Blueprint("emulation", __name__)

logger = logging.getLogger(__name__)

require_operator_session(emulation_bp)

_ACTIONS = {
    "pause": lambda service, op_id: service.pause_operation(op_id),
    "resume": lambda service, op_id: service.resume_operation(op_id),
    "stop": lambda service, op_id: service.stop_operation(op_id),
}


def _service():
    """Return the shared emulation facade."""
    from modules.emulation.facade import get_service

    return get_service()


@emulation_bp.route("/api/emulation/config")
def emulation_config_view():
    """Return the resolved ``orchestrator.emulation`` settings."""
    decoy = decoy_response()
    if decoy:
        return decoy
    return jsonify(_service().config())


@emulation_bp.route("/api/emulation/operations")
def emulation_operations():
    """List persisted operations with their status."""
    decoy = decoy_response()
    if decoy:
        return decoy
    rows = []
    for op in _service().list_operations():
        rows.append({"id": op.id, "name": op.name, "target": op.target, "status": op.status})
    return jsonify(rows)


@emulation_bp.route("/api/emulation/operations/<op_id>")
def emulation_operation(op_id: str):
    """Return one operation's status plus its timeline."""
    decoy = decoy_response()
    if decoy:
        return decoy
    service = _service()
    status = service.status(op_id)
    if "error" in status:
        return jsonify(status), 404
    return jsonify({"status": status, "timeline": service.timeline(op_id)})


@emulation_bp.route("/api/emulation/operations/<op_id>/<action>", methods=["POST"])
@csrf_guard
def emulation_operation_action(op_id: str, action: str):
    """Pause, resume or stop one operation."""
    decoy = decoy_response()
    if decoy:
        return decoy
    handler = _ACTIONS.get(action)
    if handler is None:
        return jsonify({"error": f"unknown action {action!r}", "actions": sorted(_ACTIONS)}), 400
    try:
        handler(_service(), op_id)
    except Exception:
        logger.exception("emulation action failed: %s on %s", action, op_id)
        return jsonify({"error": "operation action failed"}), 400
    return jsonify({"ok": True, "id": op_id, "action": action})


@emulation_bp.route("/api/emulation/coverage")
def emulation_coverage():
    """Return the TTP coverage matrix (text and structured rows)."""
    decoy = decoy_response()
    if decoy:
        return decoy
    coverage = _service().coverage()
    return jsonify({"matrix": coverage.matrix(), "rows": coverage.to_dict()})


@emulation_bp.route("/api/emulation/plan/<target>")
def emulation_plan(target: str):
    """Return the ranked plan for one target."""
    decoy = decoy_response()
    if decoy:
        return decoy
    try:
        result = _service().next_candidates(target, max_candidates=10)
    except Exception:
        logger.exception("emulation plan failed for %s", target)
        return jsonify({"error": "plan failed"}), 400
    return Response(json.dumps(_service().planner().to_dict(result), indent=2), mimetype="application/json")


__all__ = ["emulation_bp"]
