"""Custom tool management blueprint for the C2 dashboard.

Thin web adapter over :class:`lazyc2.tools_registry.ToolRegistry`: list,
create, view, edit and delete ``.tool`` definitions. Every filesystem
contract (name validation, atomic writes, deletion) lives in the
registry, so these views only translate HTTP to registry calls.
"""

from __future__ import annotations

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for

from lazyc2.extensions.decoy import decoy_response
from lazyc2.security.auth import requires_auth_or_session
from lazyc2.security.csrf_flow import csrf_guard
from lazyc2.tools_registry import ToolNotFound, ToolRegistry, ToolValidationError, render_command

tools_bp = Blueprint("tools", __name__)


def _registry() -> ToolRegistry:
    """Return the tool registry bound to the configured tools directory."""
    return ToolRegistry(current_app.config.get("LAZYOWN_TOOLS_DIR", "tools"))


def _payload() -> dict:
    """Return the active payload configuration through the injected loader."""
    loader = current_app.config.get("LAZYOWN_LOAD_PAYLOAD")
    return loader() if callable(loader) else {}


@tools_bp.route("/tools", methods=["GET"])
@requires_auth_or_session
def list_tools():
    """Render the stored tool list."""
    response = decoy_response()
    if response:
        return response
    return render_template("list_tools.html", tools=_registry().names())


@tools_bp.route("/tools/create", methods=["GET", "POST"])
@requires_auth_or_session
@csrf_guard
def create_tool():
    """Render the create form, or store one submitted tool."""
    response = decoy_response()
    if response:
        return response
    config = _payload()
    if request.method == "POST":
        command = render_command(request.form["command"], config)
        trigger = request.form.getlist("trigger")
        active = request.form.get("active") == "true"
        try:
            _registry().save(request.form["toolname"], command, trigger, active)
        except ToolValidationError as exc:
            abort(400, description=str(exc))
        return redirect(url_for("tools.list_tools"))
    from flask_login import current_user

    return render_template("create_tool.html", config=config, current_user=current_user)


@tools_bp.route("/tools/<toolname>", methods=["GET"])
@requires_auth_or_session
def view_tool(toolname):
    """Render one stored tool."""
    response = decoy_response()
    if response:
        return response
    try:
        tool = _registry().get(toolname)
    except (ToolNotFound, ToolValidationError):
        abort(404, description="Tool not found or invalid")
    return render_template("view_tool.html", tool=tool)


@tools_bp.route("/tools/<toolname>/update", methods=["GET", "POST"])
@requires_auth_or_session
@csrf_guard
def update_tool(toolname):
    """Render the edit form, or replace one submitted tool."""
    response = decoy_response()
    if response:
        return response
    config = _payload()
    registry = _registry()
    try:
        tool = registry.get(toolname)
    except (ToolNotFound, ToolValidationError):
        abort(404, description="Tool not found or invalid")
    if request.method == "POST":
        command = render_command(request.form["command"], config)
        trigger = request.form.getlist("trigger")
        active = request.form.get("active") == "true"
        registry.save(toolname, command, trigger, active)
        return redirect(url_for("tools.list_tools"))
    return render_template("edit_tool.html", tool=tool, config=config)


@tools_bp.route("/tools/<toolname>/delete", methods=["POST"])
@requires_auth_or_session
@csrf_guard
def delete_tool(toolname):
    """Delete one stored tool and return to the list."""
    response = decoy_response()
    if response:
        return response
    try:
        _registry().delete(toolname)
    except (ToolNotFound, ToolValidationError):
        abort(404, description="Tool not found or invalid")
    return redirect(url_for("tools.list_tools"))


__all__ = ["tools_bp"]
