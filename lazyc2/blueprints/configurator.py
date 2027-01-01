"""Loop configurator blueprint: Flask page and APIs for loop settings.

Exposes the unified launch-option catalogue, the loop skill-pack registry,
the destructive-command gate and the consolidated configurator snapshot
(profiles, pacing, selectors, limits, budget, environment, termination and
the editable beacon_loop action ladder).
Every route requires an operator session and every mutating route uses the
shared CSRF guard; writes go through :mod:`modules.loop.configurator` and
never touch the payload directly.
"""

from __future__ import annotations

import logging
from typing import Any

from flask import Blueprint, jsonify, render_template, request

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.security.csrf_flow import csrf_guard

_log = logging.getLogger("lazyc2.configurator")

configurator_bp = Blueprint("configurator", __name__)

require_operator_session(configurator_bp)


def _body() -> dict[str, Any]:
    """Return the JSON body as a mapping (never None)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@configurator_bp.route("/loop/configurator", methods=["GET"])
@configurator_bp.route("/loop/config", methods=["GET"])
def loop_configurator_page():
    """Render the loop configurator page."""
    return render_template("loop_configurator.html")


@configurator_bp.route("/loop/skills", methods=["GET"])
def loop_skills_page():
    """Render the loop skill-pack page."""
    return render_template("loop_skills.html")


@configurator_bp.route("/api/loop/options", methods=["GET"])
def api_loop_options():
    """Return the launch-option catalogue plus the destructive gate table."""
    from modules.loop import destructive, launch

    payload = launch.options_catalog()
    payload["destructive"] = destructive.catalogue()
    return jsonify(payload), 200


@configurator_bp.route("/api/loop/skills", methods=["GET"])
def api_loop_skills():
    """Return the loop skill-pack catalogue with live toggle state."""
    from modules.loop import skills

    return jsonify(skills.catalogue()), 200


@configurator_bp.route("/api/loop/skills", methods=["POST"])
@csrf_guard
def api_loop_skills_set():
    """Toggle one or more skill packs.

    Body: ``{"skill_id": "web", "enabled": true}`` or
    ``{"skills": {"web": true, "beacon": false}}``.
    """
    from modules.loop import skills

    body = _body()
    control = body.get("control")
    if isinstance(control, dict):
        body = control
    applied: list[str] = []
    try:
        if isinstance(body.get("skills"), dict):
            for skill_id, enabled in body["skills"].items():
                key = str(skill_id or "").strip().lower()
                if skills.get_skill(key) is None:
                    return jsonify({"error": f"unknown skill: {key}"}), 400
                if not isinstance(enabled, bool):
                    return jsonify({"error": "enabled must be a boolean"}), 400
                skills.set_enabled(key, enabled)
                applied.append(key)
        else:
            key = str(body.get("skill_id") or "").strip().lower()
            if skills.get_skill(key) is None:
                return jsonify({"error": f"unknown skill: {key}"}), 400
            if "enabled" not in body:
                return jsonify({"error": "enabled is required"}), 400
            if not isinstance(body.get("enabled"), bool):
                return jsonify({"error": "enabled must be a boolean"}), 400
            skills.set_enabled(key, body["enabled"])
            applied.append(key)
    except Exception as exc:
        _log.warning("skill toggle failed: %s", exc)
        return jsonify({"error": "skill toggle failed"}), 500
    payload = skills.catalogue()
    payload["applied"] = applied
    return jsonify(payload), 200


@configurator_bp.route("/api/loop/configurator", methods=["GET"])
def api_loop_configurator():
    """Return the consolidated configurator snapshot."""
    from modules.loop import configurator

    try:
        return jsonify(configurator.snapshot()), 200
    except Exception as exc:
        _log.warning("configurator snapshot failed: %s", exc)
        return jsonify({"error": "configurator unavailable"}), 500


@configurator_bp.route("/api/loop/configurator", methods=["POST"])
@csrf_guard
def api_loop_configurator_apply():
    """Apply an allowlisted configurator patch and return the fresh snapshot."""
    from modules.loop import configurator

    body = _body()
    control = body.get("control")
    if isinstance(control, dict):
        body = control
    try:
        return jsonify(configurator.apply(body)), 200
    except (KeyError, ValueError) as exc:
        _log.info("configurator request rejected: %s", exc)
        return jsonify({"error": f"invalid configurator request: {str(exc)[:160]}", "detail": str(exc)[:200]}), 400
    except Exception as exc:
        _log.warning("configurator apply failed: %s", exc)
        return jsonify({"error": "configurator write failed"}), 500


__all__ = ["api_loop_configurator", "api_loop_configurator_apply", "api_loop_options", "api_loop_skills", "configurator_bp"]
