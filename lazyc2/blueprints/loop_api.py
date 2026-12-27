"""Loop observation and control surfaces for the C2.

The dashboard reads the loop's task board, findings, pending approvals,
triggers, and durable evidence, and posts pause/resume/stop decisions. Every
route requires an operator session; every mutating route enforces CSRF. The
blueprint owns no loop logic: it delegates to the existing engine and stores.
"""

from __future__ import annotations

import json
import logging
import time

from flask import Blueprint, Response, jsonify, request

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.extensions.decoy import decoy_response
from lazyc2.security.csrf_flow import csrf_guard
from modules.code_highlight import decorate_record

loop_api_bp = Blueprint("loop_api", __name__)

logger = logging.getLogger(__name__)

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
    try:
        if key == "pause":
            ok = engine.pause_task(task_id)
        elif key == "resume":
            ok = engine.resume_task(task_id)
        else:
            ok = engine.stop_task(task_id, "stopped from C2")
    except KeyError:
        return {"task_id": task_id, "action": key, "ok": False, "error": "unknown task"}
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
    """Return findings for one task or the global catalogue when task is empty."""
    from modules.lazy_loop import LazyLoopEngine

    task_id = str(request.args.get("task", "") or "").strip()
    if not task_id:
        from modules.loop import finding_workflow

        filters = {
            "task_id": str(request.args.get("task_id", "") or ""),
            "severity": str(request.args.get("severity", "") or ""),
            "status": str(request.args.get("status", "") or ""),
            "vulnclass": str(request.args.get("vulnclass", "") or ""),
            "q": str(request.args.get("q", "") or ""),
            "sort": str(request.args.get("sort", "") or ""),
            "asset_scope": str(request.args.get("asset_scope", "") or ""),
        }
        try:
            page = max(1, int(request.args.get("page", 1) or 1))
            limit = max(1, min(200, int(request.args.get("limit", 50) or 50)))
        except (TypeError, ValueError):
            page, limit = 1, 50
        return jsonify(finding_workflow.list_findings(filters, page=page, limit=limit)), 200
    return jsonify({"findings": LazyLoopEngine().task_findings(task_id)}), 200


_REQUEST_ID_HEX = frozenset("0123456789abcdef")
REQUEST_ID_LEN = 16
APPROVAL_NOTE_LIMIT = 300


def _approval_store():
    """Return the chain approval store (lazy import, no boot coupling)."""
    from modules.chain_approval import PendingStore

    return PendingStore()


def _valid_request_id(request_id: str) -> bool:
    """Return True for a 16-char lowercase hex approval id."""
    return bool(request_id) and len(request_id) == REQUEST_ID_LEN and set(request_id) <= _REQUEST_ID_HEX


def _list_approvals(status: str | None = None) -> list[dict]:
    """Sweep expired requests and list the remaining ones."""
    store = _approval_store()
    store.expire_stale()
    return store.list(status=status)


def _decide_approval(request_id: str, approve: bool, note: str = "") -> dict | None:
    """Decide one approval request; None when unknown or already decided."""
    return _approval_store().decide(
        request_id,
        approve,
        decided_by="c2",
        note=str(note or "")[:APPROVAL_NOTE_LIMIT],
    )


@loop_api_bp.route("/api/chain_approvals", methods=["GET"])
def api_chain_approvals():
    """List confirm-step approval requests from the chain approval gate.

    Sweeps expired requests first so the dashboard never shows stale
    pending rows. Optional ``status`` query param filters one status.

    Returns:
        JSON object with ``requests`` (newest first) and ``count``.
    """
    response = decoy_response()
    if response:
        return response
    status = str(request.args.get("status", "") or "").strip() or None
    try:
        rows = _list_approvals(status)
    except Exception as exc:
        logger.error("api_chain_approvals failed: %s", exc, exc_info=True)
        return jsonify({"requests": [], "count": 0, "error": "approval list failed"}), 200
    return jsonify({"requests": rows, "count": len(rows)}), 200


@loop_api_bp.route("/api/chain_approvals/<request_id>/decide", methods=["POST"])
@csrf_guard
def api_chain_approvals_decide(request_id: str):
    """Approve or deny one pending chain approval request.

    Body is JSON: ``decision`` must be ``approve`` or ``deny`` and an
    optional ``note`` rides along. Ids are validated before any store
    access and unknown or already-decided requests answer 404.

    Args:
        request_id: Approval request id (16 hex chars).
    """
    response = decoy_response()
    if response:
        return response
    if not _valid_request_id(request_id):
        return jsonify({"error": "invalid request id"}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid request body"}), 400
    decision = str(data.get("decision", "")).strip().lower()
    if decision not in ("approve", "deny"):
        return jsonify({"error": "decision must be approve or deny"}), 400
    try:
        record = _decide_approval(request_id, decision == "approve", str(data.get("note", "") or ""))
    except Exception as exc:
        logger.error("api_chain_approvals_decide failed: %s", exc, exc_info=True)
        return jsonify({"error": "decide failed"}), 500
    if record is None:
        return jsonify({"error": "no pending approval with that id"}), 404
    return jsonify({"request": record, "status": record.get("status", "")}), 200


@loop_api_bp.route("/api/loop/approvals", methods=["GET"])
def api_loop_approvals():
    """Return pending chain approvals (optional ``status`` filter)."""
    status = str(request.args.get("status", "") or "").strip() or None
    try:
        rows = _list_approvals(status)
    except Exception as exc:
        logger.error("api_loop_approvals failed: %s", exc, exc_info=True)
        return jsonify({"approvals": [], "error": "approval list failed"}), 200
    return jsonify({"approvals": rows}), 200


@loop_api_bp.route("/api/loop/approvals/<request_id>/decide", methods=["POST"])
@csrf_guard
def api_loop_approval_decide(request_id: str):
    """Approve or deny one pending chain approval.

    Body: ``{"approve": true, "note": ""}``.
    """
    if not _valid_request_id(request_id):
        return jsonify({"error": "invalid request id"}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid request body"}), 400
    try:
        record = _decide_approval(request_id, bool(data.get("approve", False)), str(data.get("note", "") or ""))
    except Exception as exc:
        logger.error("api_loop_approval_decide failed: %s", exc, exc_info=True)
        return jsonify({"error": "decide failed"}), 500
    if record is None:
        return jsonify({"error": "unknown or already decided"}), 404
    return jsonify({"approval": record}), 200


@loop_api_bp.route("/api/loop_broadcast/stream")
def api_loop_broadcast_stream():
    """SSE live tail of one loop task's activity stream.

    Query params ``task`` (required), ``cursor`` (resume line index),
    ``interval`` (poll seconds, 0.2..5) and ``seconds`` (stream
    lifetime, max 1800). Every event carries ``id: <cursor>`` so an
    operator reconnects without gaps after a page reload.

    Returns:
        ``text/event-stream`` response with keep-alive comments.
    """
    response = decoy_response()
    if response:
        return response
    from modules.lazy_loop import LazyLoopEngine

    task_id = (request.args.get("task", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    try:
        cursor = max(0, int(request.args.get("cursor", "0") or 0))
    except ValueError:
        cursor = 0
    try:
        interval = min(5.0, max(0.2, float(request.args.get("interval", "0.5") or 0.5)))
    except ValueError:
        interval = 0.5
    try:
        seconds = min(1800.0, max(2.0, float(request.args.get("seconds", "300") or 300)))
    except ValueError:
        seconds = 300.0
    engine = LazyLoopEngine()

    def _events():
        state = {"cursor": cursor}
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                result = engine.broadcast_events(task_id, cursor=state["cursor"])
            except Exception as exc:
                logger.debug("broadcast_events failed: %s", type(exc).__name__)
                yield f"event: error\ndata: {json.dumps({'error': 'event stream failed'})}\n\n"
                return
            for record in result["items"]:
                state["cursor"] += 1
                yield f"id: {state['cursor']}\ndata: {json.dumps(decorate_record(record), ensure_ascii=False)}\n\n"
            yield ": keep-alive\n\n"
            time.sleep(interval)

    return Response(
        _events(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@loop_api_bp.route("/api/loop_broadcast")
def api_loop_broadcast():
    """Return the paginated exploration timeline for one loop task.

    Query params ``task`` (required), ``kind`` (repeatable), ``q``,
    ``order`` (asc/desc), ``page``, ``per_page``. Rows carry
    upstream/downstream neighbours and anchored assets inline so the
    board expands without extra requests.

    Returns:
        A JSON object with ``items``, ``total``, ``page``,
        ``per_page``, ``has_more`` and ``days`` keys.
    """
    response = decoy_response()
    if response:
        return response
    from modules.lazy_loop import LazyLoopEngine

    task_id = (request.args.get("task", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    kinds = [k for k in request.args.getlist("kind") if k]
    query = request.args.get("q", "") or ""
    order = (request.args.get("order", "desc") or "desc").lower()
    try:
        page = max(1, int(request.args.get("page", "1") or 1))
    except ValueError:
        page = 1
    try:
        per_page = max(1, min(100, int(request.args.get("per_page", "20") or 20)))
    except ValueError:
        per_page = 20
    try:
        result = LazyLoopEngine().broadcast(
            task_id, kinds=kinds or None, query=query, order=order, page=page, per_page=per_page
        )
    except Exception as exc:
        logger.debug("loop broadcast failed: %s", type(exc).__name__)
        return jsonify({"error": "broadcast unavailable"}), 404
    items = result.get("items")
    if isinstance(items, list):
        result["items"] = [decorate_record(row) for row in items if isinstance(row, dict)]
    return jsonify(result)


@loop_api_bp.route("/api/guard_audit")
def api_guard_audit():
    """Return guard history with pending approvals kept independent.

    Query params ``task``, ``action``, ``source``, ``q``, ``limit``,
    ``lookup`` (a ``tool_use_id`` jumping to the exact execution).
    Pending intercept requests always ride along unpaginated so paging
    through history never hides work waiting for approval.

    Returns:
        A JSON object with ``pending``, ``history`` and optional
        ``lookup`` keys.
    """
    response = decoy_response()
    if response:
        return response
    from modules.lazy_loop import Guard, InterceptQueue

    task_id = (request.args.get("task", "") or "").strip()
    guard = Guard(task_id)
    try:
        limit = max(1, min(500, int(request.args.get("limit", "50") or 50)))
    except ValueError:
        limit = 50
    history = guard.audit(
        limit=limit,
        action=request.args.get("action", "") or "",
        source=request.args.get("source", "") or "",
        query=request.args.get("q", "") or "",
    )
    try:
        pending = InterceptQueue(task_id).pending()
    except Exception:
        pending = []
    payload: dict = {"pending": pending, "history": history}
    lookup_id = (request.args.get("lookup", "") or "").strip()
    if lookup_id:
        try:
            payload["lookup"] = guard.lookup(lookup_id)
        except KeyError as exc:
            logger.debug("guard lookup failed: %s", type(exc).__name__)
            return jsonify({"error": "lookup not found"}), 404
    return jsonify(payload)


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
