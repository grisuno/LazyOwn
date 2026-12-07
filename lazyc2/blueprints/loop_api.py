"""Loop observation and control surfaces for the C2.

The dashboard reads the loop's task board, findings, pending approvals,
triggers, and durable evidence, and posts pause/resume/stop decisions. Every
route requires an operator session; every mutating route enforces CSRF. The
blueprint owns no loop logic: it delegates to the existing engine and stores.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.security.csrf_flow import csrf_guard

loop_api_bp = Blueprint("loop_api", __name__)

require_operator_session(loop_api_bp)

_CONTROL_ACTIONS = ("pause", "resume", "stop")


def control_task(task_id: str, action: str) -> dict:
    """Apply one loop control action through the existing engine.

    Args:
        task_id: Task identifier.
        action: ``pause``, ``resume`` or ``stop``.

    Returns:
        ``{"task_id", "action", "ok"}``. Unknown actions return ``ok=False``.
    """
    key = str(action or "").strip().lower()
    if key not in _CONTROL_ACTIONS:
        return {"task_id": task_id, "action": key, "ok": False, "error": "unknown action"}
    from modules.lazy_loop import LazyLoopEngine

    engine = LazyLoopEngine()
    if key == "pause":
        ok = engine.pause_task(task_id)
    elif key == "resume":
        ok = engine.resume_task(task_id)
    else:
        ok = bool(engine.store.set_status(task_id, "exhausted"))
    return {"task_id": task_id, "action": key, "ok": bool(ok)}


@loop_api_bp.route("/api/loop/tasks", methods=["GET"])
def api_loop_tasks():
    """Return the loop task board."""
    from modules.lazy_loop import LazyLoopEngine

    return jsonify({"tasks": LazyLoopEngine().list_tasks()}), 200


@loop_api_bp.route("/api/loop/tasks/<task_id>/control", methods=["POST"])
@csrf_guard
def api_loop_task_control(task_id: str):
    """Pause, resume or stop one loop task.

    Body: ``{"action": "pause|resume|stop"}``.
    """
    data = request.get_json(silent=True) or {}
    result = control_task(task_id, str(data.get("action", "") or ""))
    return jsonify(result), 200 if result.get("ok") else 400


@loop_api_bp.route("/api/loop/findings", methods=["GET"])
def api_loop_findings():
    """Return findings for one task (query param ``task``)."""
    from modules.lazy_loop import LazyLoopEngine

    task_id = str(request.args.get("task", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    return jsonify({"findings": LazyLoopEngine().task_findings(task_id)}), 200


@loop_api_bp.route("/api/loop/approvals", methods=["GET"])
def api_loop_approvals():
    """Return pending chain approvals (optional ``status`` filter)."""
    from modules.chain_approval import PendingStore

    status = str(request.args.get("status", "") or "").strip() or None
    return jsonify({"approvals": PendingStore().list(status)}), 200


@loop_api_bp.route("/api/loop/approvals/<request_id>/decide", methods=["POST"])
@csrf_guard
def api_loop_approval_decide(request_id: str):
    """Approve or deny one pending chain approval.

    Body: ``{"approve": true, "note": ""}``.
    """
    from modules.chain_approval import PendingStore

    data = request.get_json(silent=True) or {}
    record = PendingStore().decide(
        request_id,
        bool(data.get("approve", False)),
        decided_by="c2",
        note=str(data.get("note", "") or ""),
    )
    if record is None:
        return jsonify({"error": "unknown or already decided"}), 404
    return jsonify({"approval": record}), 200


@loop_api_bp.route("/api/loop/triggers", methods=["GET"])
def api_loop_triggers():
    """Return triggers for one task (query param ``task``)."""
    from modules.loop_triggers import TriggerStore

    task_id = str(request.args.get("task", "") or "").strip()
    return jsonify({"triggers": TriggerStore(task_id).list()}), 200


@loop_api_bp.route("/api/loop/evidence/<digest>", methods=["GET"])
def api_loop_evidence(digest: str):
    """Return one durable evidence snapshot (query param ``task``)."""
    from modules.evidence_store import EvidenceStore

    task_id = str(request.args.get("task", "") or "").strip()
    snapshot = EvidenceStore(task_id).fetch(digest)
    if snapshot is None:
        return jsonify({"error": "evidence not found"}), 404
    return jsonify({"evidence": snapshot}), 200


__all__ = ["control_task", "loop_api_bp"]
