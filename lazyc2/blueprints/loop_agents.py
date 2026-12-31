"""Agent, prompt, wrap-up, visibility and trigger administration routes."""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.security.csrf_flow import csrf_guard

loop_agents_bp = Blueprint("loop_agents", __name__)

require_operator_session(loop_agents_bp)

_log = logging.getLogger("lazyc2.loop_agents")


def _body() -> dict:
    """Return the JSON body as a mapping."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _error(exc: Exception, fallback: str = "request failed"):
    """Map validation/storage errors to JSON responses."""
    detail = str(exc).strip("'") or "not found"
    if isinstance(exc, KeyError):
        return jsonify({"error": detail}), 404
    if isinstance(exc, ValueError):
        detail = str(exc) or "invalid request"
        return jsonify({"error": detail}), 400
    _log.warning("agent admin error: %s", exc)
    return jsonify({"error": fallback}), 500


def _agents():
    """Return the agent admin module."""
    from modules.loop import agent_admin

    return agent_admin


@loop_agents_bp.route("/api/loop/agents", methods=["GET", "POST"])
@loop_agents_bp.route("/api/agents", methods=["GET", "POST"])
@csrf_guard
def api_agents():
    """List or create loop agents."""
    admin = _agents()
    if request.method == "GET":
        return jsonify({"agents": admin.list_agents()}), 200
    try:
        return jsonify({"agent": admin.create_agent(_body())}), 201
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>", methods=["GET", "PATCH", "PUT", "DELETE"])
@loop_agents_bp.route("/api/agents/<key>", methods=["GET", "PATCH", "PUT", "DELETE"])
@csrf_guard
def api_agent_item(key: str):
    """Read, update or delete one agent."""
    admin = _agents()
    try:
        if request.method == "GET":
            return jsonify({"agent": admin.get_agent(key)}), 200
        if request.method == "DELETE":
            return jsonify({"deleted": admin.delete_agent(key)}), 200
        return jsonify({"agent": admin.update_agent(key, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/config", methods=["GET", "PUT"])
@loop_agents_bp.route("/api/agents/<key>/config", methods=["PUT"])
@csrf_guard
def api_agent_config(key: str):
    """Read or save one agent's configuration."""
    admin = _agents()
    try:
        if request.method == "GET":
            return jsonify({"config": admin.get_config(key)}), 200
        return jsonify(admin.save_config(key, _body())), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/prompt", methods=["GET", "PUT"])
@loop_agents_bp.route("/api/agents/<key>/prompt", methods=["GET", "PUT"])
@csrf_guard
def api_agent_prompt(key: str):
    """Read or save one agent's prompt override."""
    admin = _agents()
    try:
        if request.method == "GET":
            return jsonify(admin.prompt_payload(key)), 200
        data = _body()
        text = str(data.get("text", data.get("prompt", data.get("body", ""))) or "")
        return jsonify(admin.save_prompt(key, text)), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/prompt/reset", methods=["POST"])
@loop_agents_bp.route("/api/agents/<key>/prompt/reset", methods=["POST"])
@csrf_guard
def api_agent_prompt_reset(key: str):
    """Reset one agent prompt to its default."""
    try:
        return jsonify(_agents().reset_prompt(key)), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/prompts", methods=["GET"])
@loop_agents_bp.route("/api/agents/<key>/prompts", methods=["GET"])
def api_agent_prompts(key: str):
    """Return prompt versions for one agent."""
    try:
        return jsonify({"prompts": _agents().prompt_versions(key), "agent": key}), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/variables", methods=["GET"])
@loop_agents_bp.route("/api/agents/<key>/variables", methods=["GET"])
def api_agent_variables(key: str):
    """Return template variables used by one agent prompt."""
    try:
        return jsonify({"variables": _agents().prompt_variables(key), "agent": key}), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/prompt/preview", methods=["POST"])
@loop_agents_bp.route("/api/agents/<key>/prompt/preview", methods=["POST"])
@csrf_guard
def api_agent_prompt_preview(key: str):
    """Render one agent prompt with supplied template values."""
    data = _body()
    values = data.get("values") if isinstance(data.get("values"), dict) else data
    try:
        return jsonify(_agents().preview_prompt(key, values)), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/wrapup", methods=["GET", "PUT"])
@loop_agents_bp.route("/api/agents/<key>/wrapup", methods=["PUT"])
@csrf_guard
def api_agent_wrapup(key: str):
    """Read or save a per-run wrap-up prompt."""
    admin = _agents()
    try:
        if request.method == "GET":
            family = str(request.args.get("family", "per_run") or "per_run")
            return jsonify(admin.get_wrapup(key, family)), 200
        data = _body()
        return jsonify(admin.save_wrapup(key, str(data.get("text", data.get("body", "")) or ""), "per_run")), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/wrapup/reset", methods=["POST"])
@loop_agents_bp.route("/api/agents/<key>/wrapup/reset", methods=["POST"])
@csrf_guard
def api_agent_wrapup_reset(key: str):
    """Clear the per-run wrap-up override."""
    try:
        return jsonify(_agents().reset_wrapup(key, "per_run")), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/wrapup/task-timeout", methods=["GET", "PUT"])
@loop_agents_bp.route("/api/agents/<key>/wrapup/task-timeout", methods=["PUT"])
@csrf_guard
def api_agent_wrapup_timeout(key: str):
    """Read or save the task-timeout wrap-up prompt."""
    admin = _agents()
    try:
        if request.method == "GET":
            return jsonify(admin.get_wrapup(key, "task_timeout")), 200
        data = _body()
        return jsonify(admin.save_wrapup(key, str(data.get("text", data.get("body", "")) or ""), "task_timeout")), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/wrapup/task-timeout/reset", methods=["POST"])
@loop_agents_bp.route("/api/agents/<key>/wrapup/task-timeout/reset", methods=["POST"])
@csrf_guard
def api_agent_wrapup_timeout_reset(key: str):
    """Clear the task-timeout wrap-up override."""
    try:
        return jsonify(_agents().reset_wrapup(key, "task_timeout")), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/visibility", methods=["GET", "PUT"])
@loop_agents_bp.route("/api/agents/<key>/visibility", methods=["GET", "PUT"])
@csrf_guard
def api_agent_visibility(key: str):
    """Read or replace one agent's MCP/skill visibility."""
    admin = _agents()
    try:
        if request.method == "GET":
            return jsonify(admin.get_visibility(key)), 200
        return jsonify(admin.set_visibility(key, _body())), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/loop/agents/<key>/triggers", methods=["GET", "POST"])
@loop_agents_bp.route("/api/agents/<key>/triggers", methods=["GET", "POST"])
@csrf_guard
def api_agent_triggers(key: str):
    """List or create triggers attributed to one agent."""
    admin = _agents()
    try:
        if request.method == "GET":
            return jsonify({"triggers": admin.list_triggers(key), "agent": key}), 200
        return jsonify({"trigger": admin.create_trigger(key, _body())}), 201
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/triggers/<int:trigger_id>", methods=["PATCH", "PUT", "DELETE"])
@loop_agents_bp.route("/api/loop/triggers/<int:trigger_id>", methods=["PATCH", "PUT", "DELETE"])
@csrf_guard
def api_trigger_item(trigger_id: int):
    """Update or delete one trigger."""
    admin = _agents()
    try:
        if request.method == "DELETE":
            return jsonify(
                {
                    "deleted": admin.delete_trigger(
                        trigger_id, str(request.args.get("task", "") or _body().get("task", "") or "")
                    )
                }
            ), 200
        data = _body()
        if "task" not in data and request.args.get("task"):
            data["task"] = request.args.get("task")
        return jsonify({"trigger": admin.update_trigger(trigger_id, data)}), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/visibility/<kind>/<resource_id>", methods=["GET"])
def api_resource_visibility(kind: str, resource_id: str):
    """Return which agents can see one MCP/skill resource."""
    return jsonify(_agents().resource_visibility(kind, resource_id)), 200


@loop_agents_bp.route("/api/visibility/toggle", methods=["POST"])
@csrf_guard
def api_resource_visibility_toggle():
    """Toggle agent visibility for one MCP/skill resource."""
    data = _body()
    try:
        agent = str(data.get("agent_id", data.get("agent", "")) or "")
        return jsonify(
            _agents().toggle_resource_visibility(
                str(data.get("kind", "") or ""),
                str(data.get("resource_id", data.get("id", "")) or ""),
                agent,
                bool(data.get("visible", True)),
            )
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_agents_bp.route("/api/visibility/skill/<name>", methods=["GET"])
def api_skill_visibility(name: str):
    """Return agents that can see one skill."""
    return jsonify(_agents().skill_visibility(name)), 200


@loop_agents_bp.route("/api/visibility/skill/toggle", methods=["POST"])
@csrf_guard
def api_skill_visibility_toggle():
    """Toggle one agent's visibility of a skill."""
    data = _body()
    try:
        return jsonify(
            _agents().toggle_skill_visibility(
                str(data.get("skill_name", data.get("skill", "")) or ""),
                str(data.get("agent_id", data.get("agent", "")) or ""),
                bool(data.get("visible", True)),
            )
        ), 200
    except Exception as exc:
        return _error(exc)


__all__ = ["loop_agents_bp"]
