"""Operator administration routes for the loop console.

Separate blueprint from ``loop_console`` so the large console module keeps
its page/handler concerns while this surface owns task/finding/intercept/
conversation/observability administration. Every route requires an operator
session and mutating routes enforce the shared CSRF guard.
"""

from __future__ import annotations

import json
import logging

from flask import Blueprint, Response, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.blueprints.loop_security import permission_denied_response
from lazyc2.security.route_permissions import permission_for_endpoint
from lazyc2.security.csrf_flow import csrf_guard

loop_admin_bp = Blueprint("loop_admin", __name__)

require_operator_session(loop_admin_bp)


@loop_admin_bp.before_request
def _enforce_route_permission():
    """Fail closed when a route has no RBAC permission decision."""
    permission = permission_for_endpoint(request.endpoint, request.method)
    if permission is None:
        return jsonify({"error": "permission policy missing"}), 403
    return permission_denied_response(permission)

_log = logging.getLogger("lazyc2.loop_admin")
MAX_REQUEST_JSON_BYTES = 2 * 1024 * 1024


def _body() -> dict:
    """Return the JSON body as a mapping."""
    length = request.content_length or 0
    if length > MAX_REQUEST_JSON_BYTES:
        raise RequestEntityTooLarge()
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _filters() -> dict:
    """Return the shared finding filter set from the query string."""
    return {
        "task": request.args.get("task", ""),
        "task_id": request.args.get("task_id", ""),
        "severity": request.args.get("severity", ""),
        "status": request.args.get("status", ""),
        "vulnclass": request.args.get("vulnclass", ""),
        "q": request.args.get("q", ""),
        "sort": request.args.get("sort", ""),
        "asset_scope": request.args.get("asset_scope", ""),
    }


def _int_arg(name: str, default: int, low: int = 1, high: int = 100000) -> int:
    """Parse one bounded integer query argument."""
    try:
        value = int(request.args.get(name, default) or default)
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _error(exc: Exception, fallback: str = "request failed"):
    """Map common validation/storage exceptions to JSON responses."""
    detail = str(exc).strip("'") or "not found"
    if isinstance(exc, KeyError):
        return jsonify({"error": detail}), 404
    if isinstance(exc, (ValueError, json.JSONDecodeError)):
        detail = str(exc) or "invalid request"
        return jsonify({"error": detail}), 400
    _log.warning("loop admin error: %s", exc)
    return jsonify({"error": fallback}), 500


# --------------------------------------------------------------------------
# Tasks: metadata, delete, batch control, goals, constraints, scope, assets
# --------------------------------------------------------------------------


@loop_admin_bp.route("/api/loop/tasks/control/batch", methods=["POST"])
@loop_admin_bp.route("/api/tasks/control/batch", methods=["POST"])
@csrf_guard
def api_tasks_control_batch():
    """Pause/resume/stop up to 100 tasks in one request."""
    from modules.loop import task_admin

    data = _body()
    try:
        result = task_admin.control_batch(
            data.get("task_ids") if isinstance(data.get("task_ids"), list) else data.get("ids"),
            str(data.get("action", "") or ""),
            str(data.get("reason", "") or ""),
        )
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tasks", methods=["POST"])
@loop_admin_bp.route("/api/tasks", methods=["GET", "POST"])
@csrf_guard
def api_tasks_compat():
    """List tasks or create one task (upstream /api/tasks compatibility)."""
    from modules.lazy_loop import LazyLoopEngine

    engine = LazyLoopEngine()
    if request.method == "GET":
        return jsonify({"tasks": engine.list_tasks()}), 200
    data = _body()
    goal = str(data.get("goal", "") or "").strip()
    if not goal:
        return jsonify({"error": "goal is required"}), 400
    try:
        summary = engine.create_task(goal, str(data.get("description", "") or ""))
        task_id = summary.get("task_id", "")
        if task_id and data.get("category"):
            from modules.loop.stores import TaskCategory

            TaskCategory().set(task_id, str(data.get("category")))
        for item in data.get("constraints", []) if isinstance(data.get("constraints"), list) else []:
            if isinstance(item, dict) and str(item.get("text", "")).strip():
                try:
                    engine.store.add_constraint(
                        task_id,
                        str(item.get("kind", item.get("type", "deny")) or "deny"),
                        str(item.get("text")),
                        str(item.get("scope", "both") or "both"),
                        origin="human",
                    )
                except ValueError:
                    pass
        for item in data.get("intercept_rules", []) if isinstance(data.get("intercept_rules"), list) else []:
            if isinstance(item, dict):
                try:
                    from modules.loop import intercept_admin

                    intercept_admin.create_asset_rule(item, task_id)
                except Exception as exc:
                    _log.debug("task intercept rule skipped: %s", exc)
        return jsonify({"task": {"task_id": task_id, **summary}, **summary}), 201
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tasks/<task_id>", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>", methods=["GET"])
def api_task_get(task_id: str):
    """Return one task's list metadata."""
    from modules.lazy_loop import TaskStore

    record = TaskStore().get(task_id)
    if record is None:
        return jsonify({"error": "task not found"}), 404
    from modules.loop import task_admin

    return jsonify({"task": {**record, **task_admin.task_metadata_payload(record)}}), 200


@loop_admin_bp.route("/api/loop/tasks/<task_id>", methods=["PATCH"])
@loop_admin_bp.route("/api/tasks/<task_id>", methods=["PATCH"])
@csrf_guard
def api_task_patch(task_id: str):
    """Update list metadata (name/pinned)."""
    from modules.loop import task_admin

    try:
        return jsonify({"task": task_admin.patch_metadata(task_id, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tasks/<task_id>", methods=["DELETE"])
@loop_admin_bp.route("/api/tasks/<task_id>", methods=["DELETE"])
@csrf_guard
def api_task_delete(task_id: str):
    """Delete one task record and its task-scoped store files."""
    from modules.loop import task_admin

    try:
        result = task_admin.delete_task(task_id)
        if not result.get("deleted"):
            return jsonify({"error": "task not found"}), 404
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


def _goals_list(task_id: str):
    """List goals for one task."""
    from modules.loop import task_admin

    try:
        return jsonify({"task_id": task_id, "goals": task_admin.list_goals(task_id)}), 200
    except Exception as exc:
        return _error(exc)


def _goals_add(task_id: str):
    """Add one manual goal."""
    from modules.loop import task_admin

    data = _body()
    try:
        goal = task_admin.add_goal(task_id, str(data.get("text", "") or ""), str(data.get("vulnclass", "") or ""))
        return jsonify({"goal": goal}), 200
    except Exception as exc:
        return _error(exc)


def _goal_edit(task_id: str, goal_id: int):
    """Edit one goal."""
    from modules.loop import task_admin

    data = _body()
    try:
        goal = task_admin.edit_goal(
            task_id,
            goal_id,
            str(data.get("text", "") or ""),
            data.get("vulnclass") if "vulnclass" in data else None,
        )
        return jsonify({"goal": goal}), 200
    except Exception as exc:
        return _error(exc)


def _goal_delete(task_id: str, goal_id: int):
    """Delete one goal."""
    from modules.loop import task_admin

    try:
        task_admin.delete_goal(task_id, goal_id)
        return jsonify({"ok": True}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/goals", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/goals", methods=["GET"])
def api_goals(task_id: str):
    """List manual/planner goals."""
    return _goals_list(task_id)


@loop_admin_bp.route("/api/loop/task/<task_id>/goals", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/goals", methods=["POST"])
@csrf_guard
def api_goals_add(task_id: str):
    """Add a goal (revives the task)."""
    return _goals_add(task_id)


@loop_admin_bp.route("/api/loop/task/<task_id>/goals/<int:goal_id>", methods=["PATCH"])
@loop_admin_bp.route("/api/tasks/<task_id>/goals/<int:goal_id>", methods=["PATCH"])
@csrf_guard
def api_goals_edit(task_id: str, goal_id: int):
    """Edit a goal."""
    return _goal_edit(task_id, goal_id)


@loop_admin_bp.route("/api/loop/task/<task_id>/goals/<int:goal_id>", methods=["DELETE"])
@loop_admin_bp.route("/api/tasks/<task_id>/goals/<int:goal_id>", methods=["DELETE"])
@csrf_guard
def api_goals_delete(task_id: str, goal_id: int):
    """Delete a goal."""
    return _goal_delete(task_id, goal_id)


@loop_admin_bp.route("/api/loop/task/<task_id>/constraints", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/constraints", methods=["GET"])
def api_constraints(task_id: str):
    """List allow/deny operation constraints."""
    from modules.loop import task_admin

    try:
        return jsonify({"task_id": task_id, "constraints": task_admin.list_constraints(task_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/constraints", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/constraints", methods=["POST"])
@csrf_guard
def api_constraints_add(task_id: str):
    """Add one constraint."""
    from modules.loop import task_admin

    data = _body()
    try:
        item = task_admin.add_constraint(
            task_id,
            str(data.get("text", "") or ""),
            str(data.get("kind", "deny") or "deny"),
            str(data.get("scope", "both") or "both"),
        )
        return jsonify({"constraint": item, **item}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/constraints/<int:constraint_id>", methods=["PATCH"])
@loop_admin_bp.route("/api/tasks/<task_id>/constraints/<int:constraint_id>", methods=["PATCH"])
@csrf_guard
def api_constraints_edit(task_id: str, constraint_id: int):
    """Edit one constraint."""
    from modules.loop import task_admin

    data = _body()
    try:
        item = task_admin.edit_constraint(
            task_id,
            constraint_id,
            str(data.get("text", "") or ""),
            str(data.get("kind", "deny") or "deny"),
            data.get("scope") if "scope" in data else None,
        )
        return jsonify({"constraint": item, **item}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/constraints/<int:constraint_id>", methods=["DELETE"])
@loop_admin_bp.route("/api/tasks/<task_id>/constraints/<int:constraint_id>", methods=["DELETE"])
@csrf_guard
def api_constraints_delete(task_id: str, constraint_id: int):
    """Delete one constraint."""
    from modules.loop import task_admin

    try:
        if not task_admin.delete_constraint(task_id, constraint_id):
            return jsonify({"error": "constraint not found"}), 404
        return jsonify({"ok": True}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/scope", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/scope", methods=["GET"])
def api_scope_list(task_id: str):
    """List authorized scope rows."""
    from modules.loop import task_admin

    try:
        return jsonify({"task_id": task_id, "scope": task_admin.list_scope(task_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/scope", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/scope", methods=["POST"])
@csrf_guard
def api_scope_add(task_id: str):
    """Add one authorized scope row."""
    from modules.loop import task_admin

    data = _body()
    try:
        item = task_admin.add_scope(
            task_id,
            str(data.get("kind", "ip") or "ip"),
            str(data.get("value", "") or ""),
            str(data.get("reason", "") or ""),
        )
        return jsonify({"scope": item, **item}), 201
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/scope/<int:scope_id>", methods=["DELETE"])
@loop_admin_bp.route("/api/tasks/<task_id>/scope/<int:scope_id>", methods=["DELETE"])
@csrf_guard
def api_scope_delete(task_id: str, scope_id: int):
    """Delete one scope row."""
    from modules.loop import task_admin

    try:
        if not task_admin.delete_scope(task_id, scope_id):
            return jsonify({"error": "scope not found"}), 404
        return jsonify({"ok": True}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/assets", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/assets", methods=["GET"])
def api_task_assets(task_id: str):
    """Return attached and scope-derived assets."""
    from modules.loop import task_admin

    try:
        return jsonify({"task_id": task_id, "assets": task_admin.list_task_assets(task_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/assets", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/assets", methods=["POST"])
@csrf_guard
def api_task_assets_attach(task_id: str):
    """Attach existing asset ids to a task."""
    from modules.loop import task_admin

    data = _body()
    try:
        return jsonify(task_admin.attach_assets(task_id, data.get("asset_ids") or data.get("assets") or [])), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/assets/<int:asset_id>", methods=["DELETE"])
@loop_admin_bp.route("/api/tasks/<task_id>/assets/<int:asset_id>", methods=["DELETE"])
@csrf_guard
def api_task_assets_detach(task_id: str, asset_id: int):
    """Detach one asset id from a task."""
    from modules.loop import task_admin

    try:
        if not task_admin.detach_asset(task_id, asset_id):
            return jsonify({"error": "asset not attached"}), 404
        return jsonify({"ok": True}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/asset-refs", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/asset-refs", methods=["GET"])
def api_task_asset_refs(task_id: str):
    """Return asset references to findings/intents."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.asset_refs(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intent-assets", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/intent-assets", methods=["GET"])
def api_task_intent_assets(task_id: str):
    """Return intents with their anchored assets."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.intent_assets(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/coverage-graph", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/coverage-graph", methods=["GET"])
def api_task_coverage_graph(task_id: str):
    """Return the fused intent/asset/finding coverage graph."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.coverage_graph(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intents/<int:intent_id>/control", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/intents/<int:intent_id>/control", methods=["POST"])
@csrf_guard
def api_intent_control(task_id: str, intent_id: int):
    """Pause/resume/cancel one intent."""
    from modules.loop import task_admin

    data = _body()
    try:
        return jsonify(
            task_admin.control_intent(
                task_id,
                intent_id,
                str(data.get("action", "") or ""),
                str(data.get("reason", "") or ""),
                str(data.get("mode", "soft") or "soft"),
            )
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intents/<int:intent_id>/messages", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/intents/<int:intent_id>/messages", methods=["POST"])
@csrf_guard
def api_intent_message(task_id: str, intent_id: int):
    """Inject an operator message into a paused intent and reopen it."""
    from modules.loop import task_admin

    data = _body()
    try:
        return jsonify(
            task_admin.message_intent(
                task_id, intent_id, str(data.get("message", "") or ""), str(data.get("request_id", "") or "")
            )
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intents/<int:intent_id>/rerun", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/intents/<int:intent_id>/rerun", methods=["POST"])
@csrf_guard
def api_intent_rerun(task_id: str, intent_id: int):
    """Reopen one blocked/exhausted/stopped intent."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.rerun_intent(task_id, intent_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intents/rerun-blocked", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/intents/rerun-blocked", methods=["POST"])
@csrf_guard
def api_intents_rerun_blocked(task_id: str):
    """Reopen every blocked intent of one task."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.rerun_blocked(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/llm", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/llm", methods=["GET"])
def api_task_llm_get(task_id: str):
    """Return task LLM chain resolution."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.task_llm_resolution(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/llm", methods=["PUT", "POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/llm", methods=["PUT", "POST"])
@csrf_guard
def api_task_llm_set(task_id: str):
    """Bind/replace the per-task LLM chain."""
    from modules.lazy_loop import TaskStore

    data = _body()
    members = data.get("members")
    if not isinstance(members, list):
        return jsonify({"error": "members must be a list"}), 400
    try:
        state = TaskStore().set_llm_chain(
            task_id,
            [m for m in members if isinstance(m, dict)],
            active=int(data.get("active", 0) or 0),
            rotate=bool(data.get("rotate", False)),
        )
        return jsonify({"task_id": task_id, "llm": state}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/llm/resolution", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/llm/resolution", methods=["GET"])
def api_task_llm_resolution(task_id: str):
    """Return task LLM profile resolution."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.task_llm_resolution(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tasks/<task_id>/chat/status", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/chat/status", methods=["GET"])
def api_task_chat_status(task_id: str):
    """Return whether the task chat is busy."""
    from modules.loop import conversation_admin

    try:
        return jsonify(conversation_admin.task_chat_status(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tasks/<task_id>/chat/stop", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/chat/stop", methods=["POST"])
@csrf_guard
def api_task_chat_stop(task_id: str):
    """Stop the task main chat."""
    from modules.loop import conversation_admin

    try:
        return jsonify(conversation_admin.stop_task_chat(task_id)), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Templates / categories / task archives compatibility surfaces
# --------------------------------------------------------------------------


@loop_admin_bp.route("/api/loop/templates/<template_id>", methods=["PATCH", "PUT", "DELETE"])
@loop_admin_bp.route("/api/task-templates/<template_id>", methods=["PATCH", "PUT", "DELETE"])
@csrf_guard
def api_template_item(template_id: str):
    """Update or delete one task template."""
    from modules.loop.stores import TaskTemplate

    store = TaskTemplate()
    if request.method == "DELETE":
        return jsonify({"deleted": store.remove(template_id)}), 200
    try:
        values = {key: _body()[key] for key in ("name", "goal", "description") if key in _body()}
        if not values:
            return jsonify({"error": "no editable fields supplied"}), 400
        return jsonify({"template": store.update(template_id, values)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/task-templates", methods=["GET", "POST"])
@loop_admin_bp.route("/api/task-templates/<template_id>", methods=["GET"])
@csrf_guard
def api_task_templates_compat(template_id: str | None = None):
    """Compatibility alias for task templates list/create/detail."""
    from modules.loop.stores import TaskTemplate

    store = TaskTemplate()
    if template_id is not None:
        item = store.get(template_id)
        return jsonify({"template": item}), 200 if item else (jsonify({"error": "task template not found"}), 404)
    if request.method == "GET":
        return jsonify({"templates": store.list()}), 200
    data = _body()
    try:
        return jsonify(
            {
                "template": store.add(
                    str(data.get("name", "") or ""),
                    str(data.get("goal", "") or ""),
                    str(data.get("description", "") or ""),
                )
            }
        ), 201
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/task-categories", methods=["GET", "POST"])
@csrf_guard
def api_task_categories_compat():
    """List or create named task categories."""
    from modules.loop.stores import TaskCategory

    store = TaskCategory()
    if request.method == "GET":
        return jsonify(
            {"categories": store.named(), "assignments": store.list(str(request.args.get("category", "") or ""))}
        ), 200
    data = _body()
    try:
        return jsonify({"category": store.create(str(data.get("name", "") or ""))}), 201
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/task-categories/<int:category_id>", methods=["PATCH", "PUT", "DELETE"])
@loop_admin_bp.route("/api/loop/categories/<int:category_id>", methods=["PATCH", "PUT", "DELETE"])
@csrf_guard
def api_task_category_item(category_id: int):
    """Rename or delete one named task category."""
    from modules.loop.stores import TaskCategory

    store = TaskCategory()
    if request.method == "DELETE":
        if not store.delete(category_id):
            return jsonify({"error": "task category not found"}), 404
        return jsonify({"deleted": category_id}), 200
    data = _body()
    try:
        return jsonify({"category": store.rename(category_id, str(data.get("name", "") or ""))}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tasks/category/batch", methods=["POST"])
@loop_admin_bp.route("/api/tasks/category/batch", methods=["POST"])
@csrf_guard
def api_tasks_category_batch():
    """Assign or clear a category for many tasks."""
    from modules.loop.stores import TaskCategory

    data = _body()
    ids = data.get("task_ids") if isinstance(data.get("task_ids"), list) else data.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        return jsonify({"error": "task_ids must contain 1..100 entries"}), 400
    category = str(data.get("category", "") or "")
    if "category_id" in data:
        found = next((c for c in TaskCategory().named() if str(c.get("id")) == str(data.get("category_id"))), None)
        if found is None and data.get("category_id") is not None:
            return jsonify({"error": "task category not found"}), 404
        category = found["name"] if found else ""
    results = TaskCategory().batch([str(i) for i in ids], category)
    return jsonify({"updated": len(results), "results": results}), 200


@loop_admin_bp.route("/api/loop/tasks/<task_id>/category", methods=["PATCH"])
@loop_admin_bp.route("/api/tasks/<task_id>/category", methods=["PATCH"])
@csrf_guard
def api_task_category_set(task_id: str):
    """Assign or clear the category of one task."""
    from modules.lazy_loop import TaskStore
    from modules.loop.stores import TaskCategory

    if TaskStore().get(task_id) is None:
        return jsonify({"error": "task not found"}), 404
    data = _body()
    if "category_id" not in data and "category" not in data:
        return jsonify({"error": "category_id is required"}), 400
    category = str(data.get("category", "") or "")
    if "category_id" in data:
        if data.get("category_id") is None:
            category = ""
        else:
            found = next((c for c in TaskCategory().named() if str(c.get("id")) == str(data.get("category_id"))), None)
            if found is None:
                return jsonify({"error": "task category not found"}), 404
            category = found["name"]
    return jsonify({"category": TaskCategory().set(task_id, category)}), 200


@loop_admin_bp.route("/api/loop/task-archives/<archive_id>", methods=["GET"])
@loop_admin_bp.route("/api/task-archives/<archive_id>", methods=["GET"])
def api_task_archive_get(archive_id: str):
    """Return one archive package/job detail."""
    from modules.loop import task_archive_package as archives

    job = archives.get_job(archive_id)
    if job is None:
        package = next((j for j in archives.list_packages() if str(j.get("id")) == str(archive_id)), None)
        if package is None:
            return jsonify({"error": "task archive not found"}), 404
        job = package
    return jsonify({"archive": job, **job}), 200


@loop_admin_bp.route("/api/loop/tasks/<task_id>/archive", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/archive", methods=["POST"])
@csrf_guard
def api_task_archive_queue(task_id: str):
    """Queue one task archive package job."""
    from modules.loop import task_archive_package as archives

    try:
        return jsonify({"archive": archives.submit("archive", task_id=task_id, background=True)}), 202
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tasks/archive/batch", methods=["POST"])
@loop_admin_bp.route("/api/tasks/archive/batch", methods=["POST"])
@csrf_guard
def api_tasks_archive_batch():
    """Queue archive jobs for several tasks."""
    from modules.loop import task_archive_package as archives

    ids = _body().get("task_ids") or []
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        return jsonify({"error": "task_ids must contain 1..100 entries"}), 400
    results = []
    for raw in ids:
        try:
            results.append(
                {"id": str(raw), "ok": True, "job": archives.submit("archive", task_id=str(raw), background=True)}
            )
        except Exception as exc:
            results.append({"id": str(raw), "ok": False, "error": str(exc)[:160]})
    return jsonify({"results": results}), 202


@loop_admin_bp.route("/api/loop/task-archives/<archive_id>/restore", methods=["POST"])
@loop_admin_bp.route("/api/task-archives/<archive_id>/restore", methods=["POST"])
@csrf_guard
def api_task_archive_restore(archive_id: str):
    """Queue a restore job for one archive package."""
    from modules.loop import task_archive_package as archives

    try:
        return jsonify({"archive": archives.submit("restore", archive_id=archive_id, background=True)}), 202
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task-archives/restore/batch", methods=["POST"])
@loop_admin_bp.route("/api/task-archives/restore/batch", methods=["POST"])
@csrf_guard
def api_task_archives_restore_batch():
    """Queue restore jobs for several archive ids."""
    from modules.loop import task_archive_package as archives

    ids = _body().get("archive_ids") or _body().get("ids") or []
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        return jsonify({"error": "archive_ids must contain 1..100 entries"}), 400
    results = []
    for raw in ids:
        try:
            results.append(
                {"id": str(raw), "ok": True, "job": archives.submit("restore", archive_id=str(raw), background=True)}
            )
        except Exception as exc:
            results.append({"id": str(raw), "ok": False, "error": str(exc)[:160]})
    return jsonify({"results": results}), 202


@loop_admin_bp.route("/api/loop/task-archives/<archive_id>", methods=["DELETE"])
@loop_admin_bp.route("/api/task-archives/<archive_id>", methods=["DELETE"])
@csrf_guard
def api_task_archive_delete(archive_id: str):
    """Queue delete for one archive package."""
    from modules.loop import task_archive_package as archives

    try:
        return jsonify({"archive": archives.submit("delete", archive_id=archive_id, background=True)}), 202
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task-archives/delete/batch", methods=["POST"])
@loop_admin_bp.route("/api/task-archives/delete/batch", methods=["POST"])
@csrf_guard
def api_task_archives_delete_batch():
    """Queue delete jobs for several archive ids."""
    from modules.loop import task_archive_package as archives

    ids = _body().get("archive_ids") or _body().get("ids") or []
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        return jsonify({"error": "archive_ids must contain 1..100 entries"}), 400
    results = []
    for raw in ids:
        try:
            results.append(
                {"id": str(raw), "ok": True, "job": archives.submit("delete", archive_id=str(raw), background=True)}
            )
        except Exception as exc:
            results.append({"id": str(raw), "ok": False, "error": str(exc)[:160]})
    return jsonify({"results": results}), 202


# --------------------------------------------------------------------------
# Findings workflow
# --------------------------------------------------------------------------


@loop_admin_bp.route("/api/loop/findings/groups", methods=["GET"])
@loop_admin_bp.route("/api/exploration/findings/groups", methods=["GET"])
def api_findings_groups():
    """Return findings grouped by origin task."""
    from modules.loop import finding_workflow

    try:
        result = finding_workflow.groups(
            _filters(),
            page=_int_arg("page", 1),
            limit=_int_arg("limit", 10, 1, 100),
            sort=str(request.args.get("sort", "") or ""),
        )
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/stats", methods=["GET"])
@loop_admin_bp.route("/api/exploration/findings/stats", methods=["GET"])
def api_findings_stats():
    """Return finding aggregates."""
    from modules.loop import finding_workflow

    try:
        return jsonify(finding_workflow.stats(_filters())), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/asset-tree", methods=["GET"])
@loop_admin_bp.route("/api/exploration/findings/asset-tree", methods=["GET"])
def api_findings_asset_tree():
    """Return the by-asset finding tree."""
    from modules.loop import finding_workflow

    try:
        return jsonify(finding_workflow.asset_tree(_filters())), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/export", methods=["GET"])
@loop_admin_bp.route("/api/exploration/findings/export", methods=["GET"])
def api_findings_export():
    """Export filtered/selected findings as md/json/md-zip."""
    from modules.loop import finding_workflow

    try:
        selected = [s for s in str(request.args.get("ids", "") or "").split(",") if s.strip()]
        result = finding_workflow.export_findings(
            _filters(), fmt=str(request.args.get("format", "md") or "md"), selected=selected or None
        )
        return Response(
            result["body"],
            mimetype=result["content_type"],
            headers={"Content-Disposition": f'attachment; filename="{result["filename"]}"'},
        )
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/retests/active", methods=["GET"])
@loop_admin_bp.route("/api/exploration/findings/retests/active", methods=["GET"])
def api_findings_retests_active():
    """Return active (pending/running) finding retests across tasks."""
    from modules.loop import finding_workflow

    return jsonify({"retests": finding_workflow.list_active_retests()}), 200


@loop_admin_bp.route("/api/loop/findings/<path:identifier>", methods=["GET"])
def api_finding_global_detail(identifier: str):
    """Return one finding resolved by global id or task:node id."""
    from modules.loop import finding_workflow

    try:
        return jsonify(
            {"finding": finding_workflow.get_finding(identifier, str(request.args.get("task", "") or ""))}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/<path:identifier>", methods=["PATCH"])
@loop_admin_bp.route("/api/exploration/findings/<path:identifier>", methods=["PATCH"])
@csrf_guard
def api_finding_global_patch(identifier: str):
    """Patch operator-editable finding fields."""
    from modules.loop import finding_workflow

    try:
        return jsonify(
            {"finding": finding_workflow.patch_finding(identifier, _body(), str(request.args.get("task", "") or ""))}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/<path:identifier>", methods=["DELETE"])
@loop_admin_bp.route("/api/exploration/findings/<path:identifier>", methods=["DELETE"])
@csrf_guard
def api_finding_global_delete(identifier: str):
    """Delete one finding node."""
    from modules.loop import finding_workflow

    try:
        finding_workflow.delete_finding(identifier, str(request.args.get("task", "") or ""))
        return jsonify({"ok": True}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/<path:identifier>/lineage", methods=["GET"])
@loop_admin_bp.route("/api/exploration/findings/<path:identifier>/lineage", methods=["GET"])
def api_finding_global_lineage(identifier: str):
    """Return the ancestry subgraph for one finding."""
    from modules.loop import finding_workflow

    try:
        task_id, node_id = finding_workflow.resolve_finding(identifier, str(request.args.get("task", "") or ""))
        return jsonify(finding_workflow.lineage(task_id, node_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/<path:identifier>/deepen", methods=["POST"])
@loop_admin_bp.route("/api/exploration/findings/<path:identifier>/deepen", methods=["POST"])
@csrf_guard
def api_finding_global_deepen(identifier: str):
    """Create a high-priority follow-up intent under the finding's task."""
    from modules.loop import finding_workflow

    try:
        return jsonify(
            finding_workflow.deepen(
                identifier, str(_body().get("description", "") or ""), str(request.args.get("task", "") or "")
            ),
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/<path:identifier>/retests", methods=["GET"])
@loop_admin_bp.route("/api/exploration/findings/<path:identifier>/retests", methods=["GET"])
def api_finding_global_retests(identifier: str):
    """List persisted retest records for one finding."""
    from modules.loop import finding_workflow

    try:
        task_id, node_id = finding_workflow.resolve_finding(identifier, str(request.args.get("task", "") or ""))
        return jsonify({"retests": finding_workflow.list_retests(task_id, node_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/findings/<path:identifier>/retests", methods=["POST"])
@loop_admin_bp.route("/api/exploration/findings/<path:identifier>/retests", methods=["POST"])
@csrf_guard
def api_finding_global_retest_start(identifier: str):
    """Start a retest and persist its record."""
    from modules.loop import finding_workflow

    try:
        task_id, node_id = finding_workflow.resolve_finding(identifier, str(request.args.get("task", "") or ""))
        notes = str(_body().get("notes", "") or "")
        result = finding_workflow.start_retest(task_id, node_id, notes=notes)
        return jsonify(result), 202 if result.get("created") else 200
    except Exception as exc:
        return _error(exc)


# Task-scoped finder routes keep the original /api/loop/task/<id>/findings/<id>
# shape and expose the same workflow actions.
def _task_finding_action(task_id: str, finding_id: int, action: str):
    """Dispatch one task-scoped finding workflow action."""
    from modules.loop import finding_workflow

    try:
        if action == "lineage":
            return jsonify(finding_workflow.lineage(task_id, finding_id)), 200
        if action == "deepen":
            return jsonify(
                finding_workflow.deepen(f"{task_id}:{finding_id}", str(_body().get("description", "") or ""), task_id)
            ), 200
        if action == "retests_get":
            return jsonify({"retests": finding_workflow.list_retests(task_id, finding_id)}), 200
        if action == "retests_post":
            notes = str(_body().get("notes", "") or "")
            return jsonify(finding_workflow.start_retest(task_id, finding_id, notes=notes)), 200
        if action == "patch":
            return jsonify(
                {"finding": finding_workflow.patch_finding(f"{task_id}:{finding_id}", _body(), task_id)}
            ), 200
        if action == "delete":
            finding_workflow.delete_finding(f"{task_id}:{finding_id}", task_id)
            return jsonify({"ok": True}), 200
    except Exception as exc:
        return _error(exc)
    return jsonify({"error": "unknown action"}), 400


@loop_admin_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>/lineage", methods=["GET"])
@loop_admin_bp.route("/api/tasks/<task_id>/findings/<int:finding_id>/lineage", methods=["GET"])
def api_task_finding_lineage(task_id: str, finding_id: int):
    """Return one finding's lineage."""
    return _task_finding_action(task_id, finding_id, "lineage")


@loop_admin_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>/deepen", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/findings/<int:finding_id>/deepen", methods=["POST"])
@csrf_guard
def api_task_finding_deepen(task_id: str, finding_id: int):
    """Create a finding follow-up intent."""
    return _task_finding_action(task_id, finding_id, "deepen")


@loop_admin_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>/retests", methods=["GET", "POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/findings/<int:finding_id>/retests", methods=["GET", "POST"])
@csrf_guard
def api_task_finding_retests(task_id: str, finding_id: int):
    """List or start retests for a task finding."""
    if request.method == "GET":
        return _task_finding_action(task_id, finding_id, "retests_get")
    return _task_finding_action(task_id, finding_id, "retests_post")


@loop_admin_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>", methods=["PATCH"])
@loop_admin_bp.route("/api/tasks/<task_id>/findings/<int:finding_id>", methods=["PATCH"])
@csrf_guard
def api_task_finding_patch(task_id: str, finding_id: int):
    """Patch one task finding."""
    return _task_finding_action(task_id, finding_id, "patch")


@loop_admin_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>", methods=["DELETE"])
@loop_admin_bp.route("/api/tasks/<task_id>/findings/<int:finding_id>", methods=["DELETE"])
@csrf_guard
def api_task_finding_delete(task_id: str, finding_id: int):
    """Delete one task finding."""
    return _task_finding_action(task_id, finding_id, "delete")


# --------------------------------------------------------------------------
# Intercept / asset rules / judge
# --------------------------------------------------------------------------


@loop_admin_bp.route("/api/loop/intercept/rules", methods=["GET"])
@loop_admin_bp.route("/api/intercept/rules", methods=["GET"])
def api_intercept_rules_list():
    """List global or task-level intercept rules with active state."""
    from modules.loop import intercept_admin

    try:
        task_id = str(request.args.get("task", "") or "")
        return jsonify({"rules": intercept_admin.list_rules(task_id), "task_id": task_id}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/rules/<rule_id>", methods=["PUT", "PATCH", "DELETE"])
@loop_admin_bp.route("/api/intercept/rules/<rule_id>", methods=["PUT", "PATCH", "DELETE"])
@csrf_guard
def api_intercept_rule_item(rule_id: str):
    """Update or delete one intercept rule."""
    from modules.loop import intercept_admin

    task_id = str(request.args.get("task", "") or _body().get("task", "") or "")
    try:
        if request.method == "DELETE":
            return jsonify({"deleted": intercept_admin.delete_rule(task_id, rule_id)}), 200
        return jsonify({"rule": intercept_admin.update_rule(task_id, rule_id, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/rules/<rule_id>/toggle", methods=["POST"])
@loop_admin_bp.route("/api/intercept/rules/<rule_id>/toggle", methods=["POST"])
@csrf_guard
def api_intercept_rule_toggle(rule_id: str):
    """Enable/disable one intercept rule."""
    from modules.loop import intercept_admin

    data = _body()
    task_id = str(request.args.get("task", "") or data.get("task", "") or "")
    try:
        return jsonify(intercept_admin.toggle_rule(task_id, rule_id, bool(data.get("enabled", True)))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/asset-intercept/rules", methods=["GET", "POST"])
@loop_admin_bp.route("/api/asset-intercept/rules", methods=["GET", "POST"])
@csrf_guard
def api_asset_intercept_rules():
    """List or create global asset block rules."""
    from modules.loop import intercept_admin

    if request.method == "GET":
        return jsonify({"rules": intercept_admin.list_asset_rules("")}), 200
    try:
        return jsonify({"rule": intercept_admin.create_asset_rule(_body(), "")}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/asset-intercept/rules/<int:rule_id>", methods=["PUT", "PATCH", "DELETE"])
@loop_admin_bp.route("/api/asset-intercept/rules/<int:rule_id>", methods=["PUT", "PATCH", "DELETE"])
@csrf_guard
def api_asset_intercept_rule_item(rule_id: int):
    """Update or delete one global asset rule."""
    from modules.loop import intercept_admin

    try:
        if request.method == "DELETE":
            return jsonify({"deleted": rule_id}), 200 if intercept_admin.delete_asset_rule("", rule_id) else (
                jsonify({"error": "asset rule not found"}),
                404,
            )
        return jsonify({"rule": intercept_admin.update_asset_rule("", rule_id, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/asset-intercept/rules/<int:rule_id>/toggle", methods=["POST"])
@loop_admin_bp.route("/api/asset-intercept/rules/<int:rule_id>/toggle", methods=["POST"])
@csrf_guard
def api_asset_intercept_rule_toggle(rule_id: int):
    """Enable/disable one global asset rule."""
    from modules.loop import intercept_admin

    try:
        return jsonify(intercept_admin.toggle_asset_rule("", rule_id, bool(_body().get("enabled", True)))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intercept-rules", methods=["GET", "POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/intercept-rules", methods=["GET", "POST"])
@csrf_guard
def api_task_intercept_rules(task_id: str):
    """List or create task-level block/allow asset rules."""
    from modules.loop import intercept_admin

    if request.method == "GET":
        try:
            return jsonify({"rules": intercept_admin.list_asset_rules(task_id)}), 200
        except Exception as exc:
            return _error(exc)
    try:
        return jsonify({"rule": intercept_admin.create_asset_rule(_body(), task_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intercept-rules/<int:rule_id>", methods=["PUT", "PATCH", "DELETE"])
@loop_admin_bp.route("/api/tasks/<task_id>/intercept-rules/<int:rule_id>", methods=["PUT", "PATCH", "DELETE"])
@csrf_guard
def api_task_intercept_rule_item(task_id: str, rule_id: int):
    """Update or delete one task-level block/allow rule."""
    from modules.loop import intercept_admin

    try:
        if request.method == "DELETE":
            return jsonify({"deleted": rule_id}), 200 if intercept_admin.delete_asset_rule(task_id, rule_id) else (
                jsonify({"error": "task rule not found"}),
                404,
            )
        return jsonify({"rule": intercept_admin.update_asset_rule(task_id, rule_id, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intercept-rules/<int:rule_id>/toggle", methods=["POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/intercept-rules/<int:rule_id>/toggle", methods=["POST"])
@csrf_guard
def api_task_intercept_rule_toggle(task_id: str, rule_id: int):
    """Enable/disable one task-level asset rule."""
    from modules.loop import intercept_admin

    try:
        return jsonify(intercept_admin.toggle_asset_rule(task_id, rule_id, bool(_body().get("enabled", True)))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/pending", methods=["GET"])
@loop_admin_bp.route("/api/intercept/pending", methods=["GET"])
def api_intercept_pending():
    """Return pending intercept asks."""
    from modules.loop import intercept_admin

    try:
        return jsonify({"pending": intercept_admin.pending_list(str(request.args.get("task", "") or ""))}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/history", methods=["GET"])
@loop_admin_bp.route("/api/intercept/history", methods=["GET"])
def api_intercept_history():
    """Return filtered approval history."""
    from modules.loop import intercept_admin

    try:
        result = intercept_admin.intercept_history(
            str(request.args.get("task", "") or ""),
            status=str(request.args.get("status", "") or ""),
            decision_source=str(request.args.get("decision_source", "") or ""),
            query=str(request.args.get("q", "") or ""),
            page=_int_arg("page", 1),
            size=_int_arg("size", 20, 1, 100),
        )
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/history/<int:entry_id>", methods=["GET"])
@loop_admin_bp.route("/api/intercept/history/<int:entry_id>", methods=["GET"])
def api_intercept_detail(entry_id: int):
    """Return one approval row with lookup context."""
    from modules.loop import intercept_admin

    try:
        return jsonify(intercept_admin.intercept_detail(str(request.args.get("task", "") or ""), entry_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/history/<int:entry_id>/execution", methods=["GET"])
@loop_admin_bp.route("/api/intercept/history/<int:entry_id>/execution", methods=["GET"])
def api_intercept_execution(entry_id: int):
    """Return the original call and paired result for one approval."""
    from modules.loop import intercept_admin

    try:
        return jsonify(intercept_admin.intercept_execution(str(request.args.get("task", "") or ""), entry_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/tool-config", methods=["GET", "PUT", "POST"])
@loop_admin_bp.route("/api/intercept/tool-config", methods=["GET", "PUT"])
@csrf_guard
def api_intercept_tool_config():
    """Read or replace the tools that enter intercept rule evaluation."""
    from modules.loop import intercept_admin

    if request.method == "GET":
        return jsonify(intercept_admin.get_tool_config()), 200
    try:
        return jsonify(intercept_admin.set_tool_config(_body().get("enabled_tools", []))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/judge", methods=["GET", "PUT", "POST"])
@loop_admin_bp.route("/api/intercept/judge", methods=["GET", "PUT"])
@csrf_guard
def api_intercept_judge():
    """Read or save global fallback-judge config."""
    from modules.loop import intercept_admin

    if request.method == "GET":
        return jsonify(intercept_admin.get_judge_config(str(request.args.get("task", "") or ""))), 200
    try:
        return jsonify(intercept_admin.set_judge_config(_body(), str(request.args.get("task", "") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/intercept/judge/usage", methods=["GET"])
@loop_admin_bp.route("/api/intercept/judge/usage", methods=["GET"])
def api_intercept_judge_usage():
    """Return fallback-judge cumulative and daily usage."""
    from modules.loop import intercept_admin

    return jsonify(intercept_admin.judge_usage(_int_arg("days", 30, 1, 365))), 200


# --------------------------------------------------------------------------
# Conversations / side questions
# --------------------------------------------------------------------------


@loop_admin_bp.route("/api/loop/conversations", methods=["GET", "POST"])
@loop_admin_bp.route("/api/conversations", methods=["GET", "POST"])
@csrf_guard
def api_conversations():
    """List or create conversations."""
    from modules.loop import conversation_admin

    if request.method == "GET":
        try:
            return jsonify(
                {"conversations": conversation_admin.list_conversations(str(request.args.get("task", "") or ""))}
            ), 200
        except Exception as exc:
            return _error(exc)
    data = _body()
    try:
        return jsonify(
            {
                "conversation": conversation_admin.create_conversation(
                    str(data.get("task_id", data.get("task", "")) or ""),
                    str(data.get("session", "") or ""),
                    str(data.get("title", "") or ""),
                )
            }
        ), 201
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/conversations/delete/batch", methods=["POST"])
@loop_admin_bp.route("/api/conversations/delete/batch", methods=["POST"])
@csrf_guard
def api_conversations_delete_batch():
    """Delete many conversations."""
    from modules.loop import conversation_admin

    data = _body()
    try:
        return jsonify(conversation_admin.delete_conversations_batch(data.get("ids") or [])), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/conversations/<path:conversation_id>", methods=["GET", "PATCH", "DELETE"])
@loop_admin_bp.route("/api/conversations/<path:conversation_id>", methods=["GET"])
@csrf_guard
def api_conversation_item(conversation_id: str):
    """Read, rename/update or delete one conversation."""
    from modules.loop import conversation_admin

    try:
        if request.method == "GET":
            return jsonify({"conversation": conversation_admin.get_conversation(conversation_id)}), 200
        if request.method == "DELETE":
            return jsonify({"deleted": conversation_admin.delete_conversation(conversation_id)}), 200
        data = _body()
        if "title" in data and "pinned" not in data and "profile" not in data:
            return jsonify(
                {
                    "conversation": conversation_admin.rename_conversation(
                        conversation_id, str(data.get("title", "") or "")
                    )
                }
            ), 200
        return jsonify({"conversation": conversation_admin.update_conversation(conversation_id, data)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/conversations/<path:conversation_id>", methods=["PATCH", "DELETE"])
@loop_admin_bp.route("/api/conversations/<path:conversation_id>/profile", methods=["PATCH"])
@csrf_guard
def api_conversation_item_mutate(conversation_id: str):
    """Rename/update/delete one conversation via the upstream alias."""
    from modules.loop import conversation_admin

    try:
        if request.method == "DELETE":
            return jsonify({"deleted": conversation_admin.delete_conversation(conversation_id)}), 200
        data = _body()
        if "title" in data and "pinned" not in data and "profile" not in data and "description" not in data:
            return jsonify(
                {
                    "conversation": conversation_admin.rename_conversation(
                        conversation_id, str(data.get("title", "") or "")
                    )
                }
            ), 200
        return jsonify({"conversation": conversation_admin.update_conversation(conversation_id, data)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/conversations/<path:conversation_id>/messages", methods=["GET", "POST"])
@loop_admin_bp.route("/api/conversations/<path:conversation_id>/messages", methods=["GET", "POST"])
@csrf_guard
def api_conversation_messages(conversation_id: str):
    """List or append messages in one conversation."""
    from modules.loop import conversation_admin

    if request.method == "GET":
        try:
            messages = conversation_admin.conversation_messages(conversation_id, limit=_int_arg("limit", 100, 1, 1000))
            return jsonify({"messages": messages, "conversation_id": conversation_id}), 200
        except Exception as exc:
            return _error(exc)
    data = _body()
    try:
        return jsonify(
            conversation_admin.send_conversation_message(conversation_id, str(data.get("message", "") or ""))
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/conversations/<path:conversation_id>/messages/<int:seq>", methods=["GET"])
@loop_admin_bp.route("/api/conversations/<path:conversation_id>/messages/<int:seq>", methods=["GET"])
def api_conversation_message_detail(conversation_id: str, seq: int):
    """Return one conversation message by sequence number."""
    from modules.loop import conversation_admin

    try:
        return jsonify({"message": conversation_admin.conversation_message(conversation_id, seq)}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/conversations/<path:conversation_id>/stop", methods=["POST"])
@loop_admin_bp.route("/api/conversations/<path:conversation_id>/stop", methods=["POST"])
@csrf_guard
def api_conversation_stop(conversation_id: str):
    """Stop one conversation's active answer."""
    from modules.loop import conversation_admin

    try:
        return jsonify(conversation_admin.stop_conversation(conversation_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/side-questions", methods=["GET", "POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/side-questions", methods=["GET", "POST"])
@csrf_guard
def api_task_side_questions(task_id: str):
    """List or ask a side question on one task."""
    from modules.loop import conversation_admin

    if request.method == "GET":
        try:
            session = str(request.args.get("session", "") or "")
            return jsonify(
                {
                    "questions": conversation_admin.side_question_history(
                        task_id, session=session, limit=_int_arg("limit", 100, 1, 500)
                    )
                }
            ), 200
        except Exception as exc:
            return _error(exc)
    data = _body()
    try:
        result = conversation_admin.ask_side_question(
            task_id,
            str(data.get("question", "") or ""),
            session=str(data.get("session", "btw") or "btw"),
            intent_id=int(data.get("intent_id", 0) or 0),
            request_id=str(data.get("request_id", "") or ""),
            use_llm=bool(data.get("use_llm", False)),
            background=bool(data.get("background", False)) or bool(data.get("async", False)),
        )
        return jsonify(
            {
                "request": result,
                "answer": result.get("answer", ""),
                "id": result.get("id", ""),
                "request_id": result.get("request_id", result.get("id", "")),
                "status": result.get("status", ""),
            }
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/task/<task_id>/intents/<int:intent_id>/side-questions", methods=["GET", "POST"])
@loop_admin_bp.route("/api/tasks/<task_id>/intents/<int:intent_id>/side-questions", methods=["GET", "POST"])
@csrf_guard
def api_intent_side_questions(task_id: str, intent_id: int):
    """List or ask a worker-intent side question."""
    if request.method == "GET":
        from modules.loop import conversation_admin

        try:
            return jsonify(
                {"questions": conversation_admin.side_question_history(task_id, session=f"intent-{intent_id}")}
            ), 200
        except Exception as exc:
            return _error(exc)
    data = _body()
    data["intent_id"] = intent_id
    data.setdefault("session", f"intent-{intent_id}")
    from modules.loop import conversation_admin

    try:
        result = conversation_admin.ask_side_question(
            task_id,
            str(data.get("question", "") or ""),
            session=str(data.get("session", f"intent-{intent_id}") or f"intent-{intent_id}"),
            intent_id=intent_id,
            request_id=str(data.get("request_id", "") or ""),
            use_llm=bool(data.get("use_llm", False)),
            background=bool(data.get("background", False)) or bool(data.get("async", False)),
        )
        return jsonify(
            {
                "request": result,
                "answer": result.get("answer", ""),
                "id": result.get("id", ""),
                "request_id": result.get("request_id", result.get("id", "")),
                "status": result.get("status", ""),
            }
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/conversations/<path:conversation_id>/side-questions", methods=["GET", "POST"])
@loop_admin_bp.route("/api/conversations/<path:conversation_id>/side-questions", methods=["GET", "POST"])
@csrf_guard
def api_conversation_side_questions(conversation_id: str):
    """List or ask a side question on one conversation."""
    from modules.loop import conversation_admin

    task_id, session = conversation_admin._parse_conversation_id(conversation_id)
    if request.method == "GET":
        try:
            return jsonify({"questions": conversation_admin.side_question_history(task_id, session=session)}), 200
        except Exception as exc:
            return _error(exc)
    data = _body()
    try:
        result = conversation_admin.ask_side_question(
            task_id,
            str(data.get("question", "") or ""),
            session=session,
            request_id=str(data.get("request_id", "") or ""),
            use_llm=bool(data.get("use_llm", False)),
            background=bool(data.get("background", False)) or bool(data.get("async", False)),
        )
        return jsonify(
            {
                "request": result,
                "answer": result.get("answer", ""),
                "id": result.get("id", ""),
                "request_id": result.get("request_id", result.get("id", "")),
                "status": result.get("status", ""),
            }
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/side-questions/<request_id>/cancel", methods=["POST"])
@loop_admin_bp.route("/api/side-questions/<request_id>/cancel", methods=["POST"])
@csrf_guard
def api_side_question_cancel(request_id: str):
    """Cancel one pending side-question request."""
    from modules.loop import conversation_admin

    try:
        return jsonify(conversation_admin.cancel_side_question(request_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/side-questions/<request_id>/events", methods=["GET"])
@loop_admin_bp.route("/api/side-questions/<request_id>/events", methods=["GET"])
def api_side_question_events(request_id: str):
    """Return the side-question event snapshot."""
    from modules.loop import conversation_admin

    try:
        events = conversation_admin.side_question_events(request_id)
        return jsonify({"events": events, "request": events[0]["data"] if events else {}}), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Assets / companies / ScopeSentry / workspace aliases
# --------------------------------------------------------------------------


@loop_admin_bp.route("/api/loop/assets/counts", methods=["GET"])
@loop_admin_bp.route("/api/assets/counts", methods=["GET"])
def api_asset_counts():
    """Return asset counts by kind and tested coverage."""
    from modules.loop import asset_admin

    return jsonify(asset_admin.asset_counts()), 200


@loop_admin_bp.route("/api/loop/assets", methods=["POST"])
@loop_admin_bp.route("/api/assets", methods=["GET", "POST", "DELETE"])
@csrf_guard
def api_assets_admin():
    """List, insert or delete global assets."""
    from modules.loop import asset_admin

    if request.method == "GET":
        try:
            return jsonify(
                asset_admin.list_assets(
                    kind=str(request.args.get("kind", "") or ""),
                    query=str(request.args.get("q", "") or ""),
                    dsl=str(request.args.get("dsl", "") or ""),
                    limit=_int_arg("limit", 500, 1, 5000),
                )
            ), 200
        except Exception as exc:
            return _error(exc)
    data = _body()
    try:
        if request.method == "DELETE":
            return jsonify(
                asset_admin.delete_assets(
                    data.get("ids"), str(data.get("kind", "") or ""), str(data.get("q", "") or "")
                )
            ), 200
        items = data.get("assets") if isinstance(data.get("assets"), list) else [data]
        return jsonify(asset_admin.insert_assets(items, str(data.get("task_id", data.get("task", "")) or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/companies", methods=["GET"])
def api_companies_list_admin():
    """Return companies with asset counts."""
    from modules.loop import asset_admin

    return jsonify({"companies": asset_admin.list_companies()}), 200


@loop_admin_bp.route("/api/companies", methods=["POST"])
@csrf_guard
def api_companies_create_admin():
    """Create a company."""
    from modules.loop import asset_admin

    try:
        return jsonify({"company": asset_admin.create_company(_body())}), 201
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/companies/<int:company_id>", methods=["GET", "PATCH", "PUT", "DELETE"])
@loop_admin_bp.route("/api/companies/<int:company_id>", methods=["GET", "PATCH", "PUT", "DELETE"])
@csrf_guard
def api_company_item_admin(company_id: int):
    """Read, update or delete one company."""
    from modules.loop import asset_admin

    try:
        if request.method == "GET":
            return jsonify({"company": asset_admin.get_company(company_id)}), 200
        if request.method == "DELETE":
            if not asset_admin.delete_company(company_id):
                return jsonify({"error": "company not found"}), 404
            return jsonify({"deleted": company_id}), 200
        return jsonify({"company": asset_admin.update_company(company_id, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/companies/<int:company_id>/scope", methods=["POST"])
@loop_admin_bp.route("/api/companies/<int:company_id>/scope", methods=["POST"])
@csrf_guard
def api_company_scope_admin(company_id: int):
    """Append scope patterns to one company."""
    from modules.loop import asset_admin

    try:
        return jsonify({"company": asset_admin.add_company_scope(company_id, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/companies/reattribute", methods=["POST"])
@loop_admin_bp.route("/api/companies/reattribute", methods=["POST"])
@csrf_guard
def api_companies_reattribute():
    """Recompute and return company→asset matches."""
    from modules.loop import asset_admin

    return jsonify(asset_admin.reattribute_companies()), 200


def _sentry_call(action: str):
    """Dispatch one ScopeSentry admin call with error mapping."""
    from modules.loop import asset_admin

    try:
        if action == "status":
            return jsonify(
                asset_admin.scopesentry_status(bool(request.args.get("probe", "") in ("1", "true", "yes")))
            ), 200
        if action == "datasource_get":
            return jsonify(asset_admin.get_sentry_datasource()), 200
        if action == "datasource_save":
            return jsonify(asset_admin.save_sentry_datasource(_body())), 200
        args = _body() if request.method == "POST" else dict(request.args)
        if action == "projects":
            return jsonify(asset_admin.scopesentry_projects(args)), 200
        if action == "tasks":
            return jsonify(asset_admin.scopesentry_tasks(args)), 200
    except RuntimeError as exc:
        detail = str(exc)[:300]
        return jsonify({"error": detail}), 502
    except Exception as exc:
        return _error(exc)
    return jsonify({"error": "unknown action"}), 400


@loop_admin_bp.route("/api/sync/scopesentry/status", methods=["GET"])
@loop_admin_bp.route("/api/loop/scopesentry/status", methods=["GET"])
def api_scopesentry_status():
    """Return ScopeSentry status."""
    return _sentry_call("status")


@loop_admin_bp.route("/api/sync/scopesentry/datasource", methods=["GET", "POST", "PUT"])
@loop_admin_bp.route("/api/loop/scopesentry/datasource", methods=["GET", "POST", "PUT"])
@csrf_guard
def api_scopesentry_datasource():
    """Read or save ScopeSentry datasource settings."""
    return _sentry_call("datasource_get" if request.method == "GET" else "datasource_save")


@loop_admin_bp.route("/api/sync/scopesentry/projects", methods=["GET", "POST"])
@loop_admin_bp.route("/api/loop/scopesentry/projects", methods=["GET", "POST"])
@csrf_guard
def api_scopesentry_projects():
    """List ScopeSentry projects."""
    return _sentry_call("projects")


@loop_admin_bp.route("/api/sync/scopesentry/tasks", methods=["GET", "POST"])
@loop_admin_bp.route("/api/loop/scopesentry/tasks", methods=["GET", "POST"])
@csrf_guard
def api_scopesentry_tasks():
    """List ScopeSentry tasks."""
    return _sentry_call("tasks")


def _workspace_module():
    """Return the safe workspace module."""
    from modules.loop import workspace

    return workspace


@loop_admin_bp.route("/api/workspace/list", methods=["GET"])
def api_workspace_list_alias():
    """List one workspace directory (upstream alias)."""
    try:
        return jsonify(_workspace_module().list_dir(str(request.args.get("path") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/workspace/read", methods=["GET"])
def api_workspace_read_alias():
    """Read one workspace text file."""
    try:
        return jsonify(_workspace_module().read_text(str(request.args.get("path") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/workspace/write", methods=["POST"])
@csrf_guard
def api_workspace_write_alias():
    """Write one workspace file."""
    data = _body()
    try:
        return jsonify(_workspace_module().write_text(str(data.get("path") or ""), str(data.get("content") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/workspace/mkdir", methods=["POST"])
@csrf_guard
def api_workspace_mkdir_alias():
    """Create one workspace directory."""
    try:
        return jsonify(_workspace_module().mkdir(str(_body().get("path") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/workspace/delete", methods=["DELETE", "POST"])
@csrf_guard
def api_workspace_delete_alias():
    """Delete one workspace entry."""
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(
            _workspace_module().delete(
                str(data.get("path") or request.args.get("path") or ""), recursive=bool(data.get("recursive", False))
            )
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/workspace/download", methods=["GET"])
def api_workspace_download_alias():
    """Download one workspace file."""
    from flask import send_file

    try:
        path, name = _workspace_module().file_path(str(request.args.get("path") or ""))
        return send_file(path, as_attachment=True, download_name=name)
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/workspace/upload", methods=["POST"])
@csrf_guard
def api_workspace_upload_alias():
    """Upload one workspace file."""
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "file is required"}), 400
    try:
        workspace = _workspace_module()
        data = upload.read(workspace.max_file_bytes() + 1)
        if len(data) > workspace.max_file_bytes():
            return jsonify({"error": "file too large"}), 413
        target = str(request.form.get("path") or request.args.get("path") or upload.filename or "upload.bin")
        return jsonify(workspace.write_bytes(target, data)), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Tokens / commands / tools / skills / LLM observability
# --------------------------------------------------------------------------


@loop_admin_bp.route("/api/loop/tokens/usage", methods=["GET"])
@loop_admin_bp.route("/api/tokens/usage", methods=["GET"])
def api_token_usage():
    """Return token usage totals and breakdowns."""
    from modules.loop import observability

    try:
        return jsonify(observability.token_stats(str(request.args.get("task", "") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tokens/daily", methods=["GET"])
@loop_admin_bp.route("/api/tokens/daily", methods=["GET"])
def api_token_daily():
    """Return daily token usage."""
    from modules.loop import observability

    try:
        return jsonify(
            observability.token_daily(_int_arg("days", 30, 1, 365), str(request.args.get("task", "") or ""))
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tokens/conversations", methods=["GET"])
@loop_admin_bp.route("/api/tokens/conversations", methods=["GET"])
def api_token_conversations():
    """Return token usage grouped by task/intent."""
    from modules.loop import observability

    try:
        return jsonify(observability.conversation_tokens(str(request.args.get("task", "") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/commands", methods=["GET"])
@loop_admin_bp.route("/api/commands", methods=["GET"])
def api_commands():
    """Return recent command/tool calls."""
    from modules.loop import observability

    try:
        return jsonify(
            observability.commands(
                str(request.args.get("task", "") or ""),
                limit=_int_arg("limit", 200, 1, 1000),
                query=str(request.args.get("q", "") or ""),
            )
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/commands/stats", methods=["GET"])
@loop_admin_bp.route("/api/commands/stats", methods=["GET"])
def api_command_stats():
    """Return aggregate command/tool usage."""
    from modules.loop import observability

    try:
        return jsonify(observability.command_stats(str(request.args.get("task", "") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tools", methods=["GET"])
@loop_admin_bp.route("/api/tools", methods=["GET"])
def api_tools_list():
    """Return built-in and custom tools with bindings."""
    from modules.loop import observability

    return jsonify(observability.list_tools()), 200


def _tools_item(key: str):
    """Update or reset one built-in tool."""
    from modules.loop import observability

    try:
        if request.method == "DELETE" or request.path.endswith("/reset"):
            return jsonify(observability.reset_tool(key)), 200
        return jsonify({"tool": observability.update_tool(key, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/tools/<key>", methods=["PUT", "PATCH"])
@loop_admin_bp.route("/api/tools/<key>", methods=["PUT", "PATCH"])
@csrf_guard
def api_tools_update(key: str):
    """Update one tool's operator override."""
    return _tools_item(key)


@loop_admin_bp.route("/api/loop/tools/<key>/reset", methods=["POST"])
@loop_admin_bp.route("/api/tools/<key>/reset", methods=["POST"])
@csrf_guard
def api_tools_reset(key: str):
    """Reset one tool override to seed defaults."""
    return _tools_item(key)


@loop_admin_bp.route("/api/skills", methods=["GET"])
def api_skills_list():
    """Return filesystem skills, files and usage counters."""
    from modules.loop import skills_admin

    return jsonify(skills_admin.list_skills()), 200


@loop_admin_bp.route("/api/loop/skills/missing", methods=["GET"])
@loop_admin_bp.route("/api/skills/missing", methods=["GET"])
def api_skills_missing():
    """Return unresolved skill requests."""
    from modules.loop import observability

    return jsonify(observability.missing_skills()), 200


@loop_admin_bp.route("/api/loop/skills/<name>/usage", methods=["GET"])
@loop_admin_bp.route("/api/skills/<name>/usage", methods=["GET"])
def api_skill_usage_detail(name: str):
    """Return recent usage for one skill."""
    from modules.loop import observability

    return jsonify(observability.skill_usage_detail(name)), 200


@loop_admin_bp.route("/api/loop/llm/models", methods=["GET", "POST"])
@loop_admin_bp.route("/api/llm/models", methods=["GET", "POST"])
@csrf_guard
def api_llm_models():
    """Return available LLM models/members."""
    from modules.loop import observability

    return jsonify(observability.llm_models()), 200


@loop_admin_bp.route("/api/loop/llm/test", methods=["POST"])
@loop_admin_bp.route("/api/llm/test", methods=["POST"])
@csrf_guard
def api_llm_test():
    """Test the configured LLM pool with a tiny prompt."""
    from modules.loop import observability

    data = _body()
    return jsonify(
        observability.test_llm(str(data.get("prompt", data.get("message", "Reply with OK only.")) or ""))
    ), 200


@loop_admin_bp.route("/api/loop/llm/pool", methods=["GET"])
@loop_admin_bp.route("/api/llm/pool", methods=["GET"])
def api_llm_pool():
    """Return LLM pool status and breaker health."""
    from modules.loop import observability

    return jsonify(observability.llm_pool_status()), 200


@loop_admin_bp.route("/api/loop/llm/pool/reset", methods=["POST"])
@loop_admin_bp.route("/api/llm/pool/reset", methods=["POST"])
@csrf_guard
def api_llm_pool_reset():
    """Reset one or all LLM breaker states."""
    from modules.loop import observability

    return jsonify(observability.reset_llm_pool(str(_body().get("member_id", "") or ""))), 200


@loop_admin_bp.route("/api/loop/llm/retry-policy", methods=["GET", "POST"])
@loop_admin_bp.route("/api/llm/retry-policy", methods=["GET", "POST"])
@csrf_guard
def api_llm_retry_policy():
    """Read or save LLM retry policy layers."""
    from modules.loop import observability

    if request.method == "GET":
        return jsonify({"policy": observability.get_retry_policy()}), 200
    try:
        return jsonify(observability.save_retry_policy(_body())), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/llm/profiles", methods=["GET", "POST"])
@loop_admin_bp.route("/api/llm/profiles", methods=["GET", "POST"])
@csrf_guard
def api_llm_profiles():
    """List or update the managed LLM profile."""
    from modules.loop import observability

    if request.method == "GET":
        return jsonify(observability.llm_profiles()), 200
    try:
        return jsonify(observability.save_llm_profile(_body())), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/llm/profiles/active", methods=["GET", "POST"])
@loop_admin_bp.route("/api/llm/profiles/active", methods=["GET", "POST"])
@csrf_guard
def api_llm_profile_active():
    """Return or activate the local profile."""
    from modules.loop import observability

    if request.method == "GET":
        return jsonify(observability.llm_profiles()["active"]), 200
    try:
        return jsonify(observability.llm_profile_action("activate", str(_body().get("id", "local") or "local"))), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/llm/profiles/<profile_id>", methods=["GET", "DELETE"])
@loop_admin_bp.route("/api/llm/profiles/<profile_id>", methods=["GET", "DELETE"])
@csrf_guard
def api_llm_profile_item(profile_id: str):
    """Read/delete one managed profile (only local is supported)."""
    from modules.loop import observability

    if request.method == "GET":
        if str(profile_id) not in ("local", "local-profile", "default"):
            return jsonify({"error": "profile not found"}), 404
        return jsonify({"profile": observability.llm_profiles()["active"]}), 200
    try:
        return jsonify(observability.llm_profile_action("delete", profile_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_admin_bp.route("/api/loop/llm/records/tasks", methods=["GET"])
@loop_admin_bp.route("/api/llm/records/tasks", methods=["GET"])
def api_llm_records_tasks():
    """Return tasks that have raw LLM records."""
    from modules.lazy_loop import LlmPool

    records = LlmPool().raw_records(500)
    task_ids = []
    for record in records:
        task_id = str(record.get("task_id", "") or "")
        if task_id and task_id not in task_ids:
            task_ids.append(task_id)
    return jsonify({"tasks": task_ids, "total": len(task_ids)}), 200


@loop_admin_bp.route("/api/loop/llm/records/by-model", methods=["GET"])
@loop_admin_bp.route("/api/llm/records/by-model", methods=["GET"])
def api_llm_records_by_model():
    """Return raw-record token/char totals grouped by model."""
    from modules.loop import observability

    return jsonify(observability.llm_records_by_model(str(request.args.get("task", "") or ""))), 200


@loop_admin_bp.route("/api/loop/llm/records/<int:record_id>", methods=["GET"])
@loop_admin_bp.route("/api/llm/records/<int:record_id>", methods=["GET"])
def api_llm_record_detail(record_id: int):
    """Return one raw LLM record by 1-based newest index."""
    from modules.lazy_loop import LlmPool

    records = LlmPool().raw_records(500)
    if int(record_id) <= 0 or int(record_id) > len(records):
        return jsonify({"error": "record not found"}), 404
    return jsonify({"record": records[int(record_id) - 1]}), 200


@loop_admin_bp.route("/api/loop/tasks/<task_id>/llm-resolution", methods=["GET"])
def api_tasks_llm_resolution_alias(task_id: str):
    """Compatibility alias for task LLM resolution."""
    from modules.loop import task_admin

    try:
        return jsonify(task_admin.task_llm_resolution(task_id)), 200
    except Exception as exc:
        return _error(exc)


__all__ = ["loop_admin_bp"]
