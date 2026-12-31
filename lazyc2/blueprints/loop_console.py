"""Loop Console blueprint — the autonomous-loop operator surface for the C2.

Serves the tabbed Loop Console pages (task board, task detail, findings,
traffic, assets, agents, LLM, intercept, chat, catalogue) and the JSON
routes that back them. Every route requires an operator session and every
mutating route enforces the shared CSRF policy.

The blueprint owns no loop logic: it delegates to the existing engine and
stores (``LazyLoopEngine``, ``SideQuestions``, ``TaskArchive``,
``TaskTemplate``, ``TaskCategory``, ``CompanyScope``, ``InterceptQueue``,
``Guard``, ``TaskChat``, ``harness_prompts`` and ``prompt_store``).
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, jsonify, render_template, request
from werkzeug.exceptions import RequestEntityTooLarge

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.blueprints.loop_security import permission_denied_response
from lazyc2.security.route_permissions import permission_for_endpoint
from lazyc2.security.csrf_flow import csrf_guard

_log = logging.getLogger("lazyc2.loop_console")
MAX_REQUEST_JSON_BYTES = 2 * 1024 * 1024

loop_console_bp = Blueprint("loop_console", __name__)

require_operator_session(loop_console_bp)


@loop_console_bp.before_request
def _enforce_route_permission():
    """Fail closed when a route has no RBAC permission decision."""
    permission = permission_for_endpoint(request.endpoint, request.method)
    if permission is None:
        return jsonify({"error": "permission policy missing"}), 403
    return permission_denied_response(permission)


def _task() -> str:
    """Return the requested task id from query/body or an empty string."""
    value = request.args.get("task") or (request.get_json(silent=True) or {}).get("task") or ""
    return str(value).strip()


def _body() -> dict[str, Any]:
    """Return the JSON body as a mapping (never ``None``)."""
    length = request.content_length or 0
    if length > MAX_REQUEST_JSON_BYTES:
        raise RequestEntityTooLarge()
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _engine():
    """Return a fresh loop engine instance."""
    from modules.lazy_loop import LazyLoopEngine

    return LazyLoopEngine()


def _loop_service():
    """Return a fresh read-only loop service for one request."""
    from modules.loop.service import LoopService

    return LoopService()


def _int_query(name: str, default: int, low: int = 0, high: int = 1000) -> int:
    """Parse one bounded integer query argument with a fallback."""
    try:
        value = int(request.args.get(name, default) or default)
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _bool_query(name: str) -> bool:
    """Return whether a query flag is truthy."""
    return str(request.args.get(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


def _sse_stream(
    service: Any, *, after_id: int, task_id: str, kind: str, follow: bool, once: bool, poll_sec: float, max_sec: float
):
    """Yield SSE frames for loop engine events from a cursor.

    Replays stored events first. When ``follow`` is enabled and ``once`` is
    false, polls for new events until ``max_sec`` elapses or the client
    disconnects.
    """
    cursor = max(0, int(after_id or 0))
    started = time.monotonic()
    yield "retry: 3000\n"
    yield ": connected\n\n"
    poll = max(0.05, min(5.0, float(poll_sec or 0.5)))
    duration = max(0.0, float(max_sec or 0.0))
    last_ping = started
    while True:
        rows = service.events(cursor, task_id=task_id, kind=kind, limit=500)
        for row in rows:
            row_id = int(row.get("id", 0) or 0)
            if row_id > cursor:
                cursor = row_id
            payload = json.dumps(row, default=str)
            yield f"id: {cursor}\nevent: loop\ndata: {payload}\n\n"
        if once or not follow:
            yield "event: done\ndata: {}\n\n"
            return
        if duration and time.monotonic() - started >= duration:
            yield "event: done\ndata: {}\n\n"
            return
        now = time.monotonic()
        if now - last_ping >= 15.0:
            last_ping = now
            yield ": keepalive\n\n"
        time.sleep(poll)


def _store_dir() -> Path:
    """Return the loop store directory."""
    from modules.loop.paths import STORE_DIR

    return Path(STORE_DIR)


def _archive_path(raw: str) -> Path:
    """Resolve and validate an archive path inside the loop store.

    The path is untrusted request input: it is canonicalised with
    ``os.path.realpath`` and containment-checked against the loop store
    through the shared :func:`core.paths.realpath_contained` guard before
    any filesystem access.

    Args:
        raw: Operator-supplied archive path.

    Returns:
        The resolved path.

    Raises:
        ValueError: The path is missing, escapes the store, or is not an
            archive snapshot.
    """
    from core.errors import SecurityViolation
    from core.paths import realpath_contained

    text = str(raw or "").strip()
    if not text:
        raise ValueError("archive path is required")
    try:
        candidate = Path(realpath_contained(text, str(_store_dir())))
    except SecurityViolation as exc:
        raise ValueError("archive path escapes the loop store") from exc
    if not candidate.name.startswith("archive_") or candidate.suffix != ".json":
        raise ValueError("not an archive snapshot")
    return candidate


# --------------------------------------------------------------------------
# Pages
# --------------------------------------------------------------------------


@loop_console_bp.route("/loop", methods=["GET"])
def loop_console_page():
    """Render the Loop Console task board."""
    return render_template("loop_console.html")


@loop_console_bp.route("/loop/campaign", methods=["GET"])
def loop_campaign_page():
    """Render the campaign consolidator and ML report console."""
    return render_template("loop_campaign.html")


@loop_console_bp.route("/loop/task/<task_id>", methods=["GET"])
def loop_task_page(task_id: str):
    """Render the task detail console for one loop task."""
    return render_template("loop_task_detail.html", task_id=task_id)


@loop_console_bp.route("/loop/findings", methods=["GET"])
def loop_findings_page():
    """Render the findings explorer."""
    return render_template("loop_findings.html")


@loop_console_bp.route("/loop/traffic", methods=["GET"])
def loop_traffic_page():
    """Render the captured traffic browser."""
    return render_template("loop_traffic.html")


@loop_console_bp.route("/loop/assets", methods=["GET"])
def loop_assets_page():
    """Render the asset graph explorer."""
    return render_template("loop_assets.html")


@loop_console_bp.route("/loop/labs", methods=["GET"])
def loop_labs_page():
    """Render the labs and gyms catalogue page."""
    return render_template("loop_labs.html")


@loop_console_bp.route("/loop/research", methods=["GET"])
def loop_research_page():
    """Render the experiments, flags and pivots research page."""
    return render_template("loop_research.html", task_id=_task())


@loop_console_bp.route("/loop/agents", methods=["GET"])
def loop_agents_page():
    """Render the agents, prompts and triggers editor."""
    return render_template("loop_agents.html")


@loop_console_bp.route("/loop/prompts", methods=["GET"])
def loop_prompts_page():
    """Render the full auto-loop prompt document editor and version history."""
    return render_template("loop_prompts.html")


@loop_console_bp.route("/loop/llm", methods=["GET"])
def loop_llm_page():
    """Render the LLM pool health and retry page."""
    return render_template("loop_llm.html")


@loop_console_bp.route("/loop/intercept", methods=["GET"])
def loop_intercept_page():
    """Render the intercept rules and approvals page."""
    return render_template("loop_intercept.html")


@loop_console_bp.route("/loop/approvals", methods=["GET"])
def loop_approvals_page():
    """Render the unified pending approvals and guard history console."""
    return render_template("loop_approvals.html")


@loop_console_bp.route("/loop/chat", methods=["GET"])
def loop_chat_page():
    """Render the operator chat and side-question console."""
    return render_template("loop_chat.html")


@loop_console_bp.route("/loop/catalog", methods=["GET"])
def loop_catalog_page():
    """Render the tool, skill and MCP catalogue."""
    return render_template("loop_catalog.html")


@loop_console_bp.route("/loop/security", methods=["GET"])
def loop_security_page():
    """Render the loop runtime guard, intel, validation and evolution console."""
    return render_template("loop_security.html")


@loop_console_bp.route("/loop/workspace", methods=["GET"])
def loop_workspace_page():
    """Render the safe loop workspace file browser."""
    return render_template("loop_workspace.html")


@loop_console_bp.route("/loop/settings", methods=["GET"])
def loop_settings_page():
    """Render the runtime settings and self-update page."""
    return render_template("loop_settings.html")


@loop_console_bp.route("/loop/logs", methods=["GET"])
def loop_logs_page():
    """Render the bounded application log tail console."""
    return render_template("loop_logs.html")


@loop_console_bp.route("/api/loop/logs/history", methods=["GET"])
def api_loop_logs_history():
    """Return bounded in-memory application log history."""
    from modules.loop import log_tail

    log_tail.install()
    return jsonify(
        log_tail.history(
            limit=_int_query("limit", 200, 1, log_tail.MAX_LINES),
            level=str(request.args.get("level", "") or ""),
            query=str(request.args.get("q", "") or ""),
            cursor=_int_query("cursor", 0, 0, 10_000_000),
        )
    ), 200


@loop_console_bp.route("/api/loop/logs/stream", methods=["GET"])
def api_loop_logs_stream():
    """SSE tail of the bounded application log ring."""
    from flask import Response

    from modules.loop import log_tail

    log_tail.install()
    cursor = _int_query("cursor", 0, 0, 10_000_000)

    def _events():
        state = {"cursor": cursor, "deadline": time.time() + 120.0}
        while time.time() < state["deadline"]:
            data = log_tail.history(limit=200, cursor=state["cursor"])
            for item in data.get("items", []):
                state["cursor"] = int(item.get("seq", state["cursor"]))
                yield f"id: {state['cursor']}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            yield ": keep-alive\n\n"
            time.sleep(1.0)

    return Response(
        _events(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@loop_console_bp.route("/loop/notify", methods=["GET"])
def loop_notify_page():
    """Render the notification channel and delivery console."""
    return render_template("loop_notify.html")


@loop_console_bp.route("/loop/mcp", methods=["GET"])
def loop_mcp_page():
    """Render the upstream MCP registry, discovery cache and invocation console."""
    return render_template("loop_mcp.html")


@loop_console_bp.route("/loop/archives", methods=["GET"])
def loop_archives_page():
    """Render the tar.zst task archive package and job console."""
    return render_template("loop_archives.html")


@loop_console_bp.route("/loop/context", methods=["GET"])
def loop_context_page():
    """Render NoA context archives, live blackboard and evidence blobs."""
    return render_template("loop_context.html")


@loop_console_bp.route("/loop/tools", methods=["GET"])
def loop_tools_page():
    """Render the custom tool CRUD/editor and test console."""
    return render_template("loop_tools.html")


@loop_console_bp.route("/api/loop/tool/custom", methods=["GET"])
@loop_console_bp.route("/api/tools/custom", methods=["GET"])
def api_custom_tools_list():
    """List operator-defined custom tools."""
    from modules import custom_tools

    return jsonify({"tools": custom_tools.list_tools()}), 200


def _custom_tool_fields(data: dict[str, Any]) -> dict[str, Any]:
    """Extract accepted custom-tool fields from a request mapping."""
    fields = {
        "description": str(data.get("description", "") or ""),
        "method": str(data.get("method", "GET") or "GET"),
        "body": str(data.get("body", "") or ""),
        "timeout": float(data.get("timeout", data.get("timeout_sec", 60.0)) or 60.0),
        "trigger": data.get("trigger", ""),
        "schema": data.get("schema") if isinstance(data.get("schema"), dict) else {},
        "agents": data.get("agents") if isinstance(data.get("agents"), list) else [],
        "enabled": bool(data.get("enabled", True)),
        "deferred": bool(data.get("deferred", False)),
        "headers": data.get("headers") if isinstance(data.get("headers"), dict) else {},
        "code": str(data.get("code", "") or ""),
    }
    return fields


@loop_console_bp.route("/api/loop/tool/custom", methods=["POST"])
@loop_console_bp.route("/api/tools/custom", methods=["POST"])
@csrf_guard
def api_custom_tools_create():
    """Create or update one custom tool. Body: name/kind/target plus fields."""
    from modules import custom_tools

    data = _body()
    name = str(data.get("name", data.get("key", "")) or "").strip()
    kind = str(data.get("kind", "command") or "command").strip().lower()
    target = str(data.get("target", data.get("command", "") or "") or "")
    if kind == "http" and not (target or data.get("url")):
        return jsonify({"error": "http tool target/url is required"}), 400
    if kind == "http" and not data.get("schema"):
        return jsonify({"error": "http tools require a parameter JSON schema"}), 400
    target = target or str(data.get("url", "") or "")
    try:
        if custom_tools.get_tool(name) and not bool(data.get("overwrite", True)):
            return jsonify({"error": "custom tool already exists"}), 409
        entry = custom_tools.add_tool(name, kind, target, **_custom_tool_fields(data))
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    except Exception as exc:
        _log.warning("custom tool save failed: %s", exc)
        return jsonify({"error": "custom tool save failed"}), 500
    return jsonify({"tool": entry}), 201


@loop_console_bp.route("/api/loop/tool/custom/<name>", methods=["PUT", "POST"])
@loop_console_bp.route("/api/tools/custom/<name>", methods=["PUT", "POST"])
@csrf_guard
def api_custom_tools_update(name: str):
    """Update one existing custom tool by name."""
    from modules import custom_tools

    data = _body()
    fields = _custom_tool_fields(data)
    if "kind" in data:
        fields["kind"] = str(data.get("kind", "") or "").strip().lower()
    if "target" in data or "command" in data:
        fields["target"] = str(data.get("target", data.get("command", "")) or "")
    if "name" in data or "key" in data:
        new_name = str(data.get("name", data.get("key", "")) or "").strip()
        if new_name and new_name != name:
            fields["rename"] = new_name
    try:
        existing = custom_tools.get_tool(name)
        if existing is None:
            return jsonify({"error": "unknown custom tool"}), 404
        if fields.get("rename"):
            new_name = custom_tools.validate_name(fields["rename"])
            if custom_tools.get_tool(new_name) is not None:
                return jsonify({"error": "custom tool already exists"}), 409
            custom_tools.remove_tool(name)
            merged = dict(existing)
            merged.update(fields)
            merged["name"] = new_name
            entry = custom_tools.add_tool(
                new_name,
                str(merged.get("kind", "command")),
                str(merged.get("target", "")),
                description=str(merged.get("description", "")),
                method=str(merged.get("method", "GET")),
                body=str(merged.get("body", "")),
                timeout=float(merged.get("timeout", 60.0) or 60.0),
                trigger=merged.get("trigger", ""),
                schema=merged.get("schema") or {},
                agents=merged.get("agents") or [],
                enabled=bool(merged.get("enabled", True)),
                deferred=bool(merged.get("deferred", False)),
                headers=merged.get("headers") or {},
                code=str(merged.get("code", "") or ""),
            )
        else:
            fields.pop("rename", None)
            entry = custom_tools.update_tool(name, **fields)
    except KeyError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 404
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    return jsonify({"tool": entry}), 200


@loop_console_bp.route("/api/loop/tool/custom/<name>", methods=["DELETE"])
@loop_console_bp.route("/api/tools/custom/<name>", methods=["DELETE"])
@csrf_guard
def api_custom_tools_delete(name: str):
    """Delete one custom tool by name."""
    from modules import custom_tools

    custom_tools.remove_tool(name)
    return jsonify({"deleted": name}), 200


@loop_console_bp.route("/api/loop/tool/custom/test", methods=["POST"])
@loop_console_bp.route("/api/tools/custom/test", methods=["POST"])
@csrf_guard
def api_custom_tools_test():
    """Dry-run a possibly unsaved custom tool spec with sample args."""
    from modules import custom_tools

    data = _body()
    spec = dict(data)
    if data.get("name") and not data.get("kind"):
        stored = custom_tools.get_tool(str(data.get("name", "")))
        if stored:
            spec = {**stored, **data}
    try:
        result = custom_tools.test_tool(
            spec,
            arg=str(data.get("arg", "") or ""),
            params=data.get("params") if isinstance(data.get("params"), dict) else {},
        )
    except Exception as exc:
        detail = f"execution failed: {exc}"
        return jsonify({"output": detail, "is_error": True}), 200
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/noa", methods=["GET"])
def api_noa_state():
    """Return NoA settings, task archives and stats."""
    from modules.loop import noa

    task_id = _task()
    return (
        jsonify(
            {
                "config": noa.config(),
                "settings": noa.config(),
                "archives": noa.list_archives(task_id, limit=_int_query("limit", 100, 1, 500)) if task_id else [],
                "stats": noa.stats(task_id) if task_id else {"archives": 0, "characters": 0, "enabled": noa.enabled()},
                "task": task_id,
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/noa/settings", methods=["POST"])
@csrf_guard
def api_noa_settings():
    """Update NoA context takeover settings."""
    from modules.loop import noa

    data = _body()
    updates = {key: data[key] for key in ("enabled", "max_chars", "keep_recent", "summary_chars") if key in data}
    return jsonify({"config": noa.set_settings(updates)}), 200


@loop_console_bp.route("/api/loop/noa/compress", methods=["POST"])
@csrf_guard
def api_noa_compress():
    """Archive and compress one conversation or text body."""
    from modules.loop import noa

    data = _body()
    task_id = str(data.get("task", "") or "").strip() or _task()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    session_id = str(data.get("session_id", "operator") or "operator")
    messages = data.get("messages")
    if isinstance(messages, list):
        result = noa.compress_messages(
            task_id,
            messages,
            session_id=session_id,
            budget=int(data.get("budget", 0) or 0),
            keep_recent=int(data.get("keep_recent", 0) or 0),
        )
        return jsonify(
            {
                "compacted": result.get("compacted"),
                "archive": result.get("archive"),
                "summary": result.get("summary"),
                "chars": result.get("chars", 0),
            }
        ), 200
    text = str(data.get("text", "") or "")
    if not text.strip():
        return jsonify({"error": "text or messages is required"}), 400
    result = noa.compress_text(
        task_id,
        text,
        session_id=session_id,
        kind=str(data.get("kind", "text") or "text"),
        limit=int(data.get("limit", 0) or 0),
    )
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/noa/restore", methods=["POST"])
@csrf_guard
def api_noa_restore():
    """Restore one NoA archive, optionally writing it back to conversations."""
    from modules.loop import noa

    data = _body()
    task_id = str(data.get("task", "") or "").strip() or _task()
    archive_id = str(data.get("id", "") or data.get("archive_id", "") or "").strip()
    if not task_id or not archive_id:
        return jsonify({"error": "task and id are required"}), 400
    try:
        result = noa.restore(
            task_id,
            archive_id,
            target=str(data.get("target", "") or ""),
            intent_id=int(data.get("intent_id", 0) or 0),
        )
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    except KeyError:
        return jsonify({"error": "unknown archive"}), 404
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/noa/verify", methods=["POST"])
@csrf_guard
def api_noa_verify():
    """Verify one archive checksum."""
    from modules.loop import noa

    data = _body()
    task_id = str(data.get("task", "") or "").strip() or _task()
    archive_id = str(data.get("id", "") or data.get("archive_id", "") or "").strip()
    if not task_id or not archive_id:
        return jsonify({"error": "task and id are required"}), 400
    try:
        return jsonify(noa.verify_archive(task_id, archive_id)), 200
    except KeyError:
        return jsonify({"error": "unknown archive"}), 404


@loop_console_bp.route("/api/loop/task/<task_id>/blackboard", methods=["GET"])
def api_blackboard(task_id: str):
    """Return the live read-only blackboard inherited from source tasks."""
    from modules.loop import blackboard

    limit = _int_query("limit", blackboard.DEFAULT_LIMIT, 1, blackboard.MAX_LIMIT)
    return jsonify(blackboard.view(task_id, limit=limit)), 200


@loop_console_bp.route("/api/loop/task/<task_id>/blackboard/sources", methods=["POST"])
@csrf_guard
def api_blackboard_sources(task_id: str):
    """Set the live source task chain for one task."""
    from modules.loop import blackboard

    data = _body()
    sources = data.get("source_task_ids") if isinstance(data.get("source_task_ids"), list) else []
    return jsonify(blackboard.set_sources(task_id, sources)), 200


@loop_console_bp.route("/api/loop/tasks/spawn", methods=["POST"])
@csrf_guard
def api_spawn_task():
    """Spawn a child task inheriting live read-only source task views."""
    goal = str(_body().get("goal", "") or "").strip()
    if not goal:
        return jsonify({"error": "goal is required"}), 400
    sources = _body().get("source_task_ids") if isinstance(_body().get("source_task_ids"), list) else []
    try:
        summary = _engine().spawn_task(goal, [str(item) for item in sources], str(_body().get("description", "") or ""))
    except Exception as exc:
        _log.warning("spawn task failed: %s", exc)
        return jsonify({"error": "spawn failed"}), 500
    return jsonify(summary), 201


@loop_console_bp.route("/api/loop/task-archives", methods=["GET"])
def api_task_archives():
    """Return tar.zst task archive jobs, packages and counters."""
    from modules.loop import task_archive_package

    return jsonify(
        {
            "jobs": task_archive_package.list_jobs(limit=_int_query("limit", 100, 1, 500)),
            "packages": task_archive_package.list_packages(),
            "stats": task_archive_package.stats(),
        }
    ), 200


@loop_console_bp.route("/api/loop/task-archives/archive", methods=["POST"])
@csrf_guard
def api_task_archives_archive():
    """Queue a bg task archive job. Body: ``{"task"}``."""
    from modules.loop import task_archive_package

    task_id = str(_body().get("task", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    try:
        job = task_archive_package.submit("archive", task_id=task_id)
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    return jsonify({"job": job}), 202


@loop_console_bp.route("/api/loop/task-archives/restore", methods=["POST"])
@csrf_guard
def api_task_archives_restore():
    """Queue a bg restore job. Body: ``{"archive_id" or "path"}``."""
    from modules.loop import task_archive_package

    data = _body()
    archive_id = str(data.get("archive_id", "") or "").strip()
    path = str(data.get("path", "") or "").strip()
    if not archive_id and not path:
        return jsonify({"error": "archive_id or path is required"}), 400
    try:
        job = task_archive_package.submit("restore", archive_id=archive_id, path=path)
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    return jsonify({"job": job}), 202


@loop_console_bp.route("/api/loop/task-archives/delete", methods=["POST"])
@csrf_guard
def api_task_archives_delete():
    """Queue a bg delete-package job. Body: ``{"archive_id" or "path"}``."""
    from modules.loop import task_archive_package

    data = _body()
    archive_id = str(data.get("archive_id", "") or "").strip()
    path = str(data.get("path", "") or "").strip()
    if not archive_id and not path:
        return jsonify({"error": "archive_id or path is required"}), 400
    try:
        job = task_archive_package.submit("delete", archive_id=archive_id, path=path)
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    return jsonify({"job": job}), 202


@loop_console_bp.route("/api/loop/task-archives/jobs/<job_id>", methods=["GET"])
def api_task_archive_job(job_id: str):
    """Return one archive job's status/progress."""
    from modules.loop import task_archive_package

    job = task_archive_package.get_job(job_id)
    if job is None:
        return jsonify({"error": "unknown job"}), 404
    return jsonify({"job": job}), 200


@loop_console_bp.route("/api/loop/mcp", methods=["GET"])
def api_mcp_servers():
    """List upstream MCP servers, cached tools and registry stats."""
    from modules.loop import mcp_registry

    return jsonify(
        {
            "servers": mcp_registry.list_servers(),
            "tools": mcp_registry.cached_tools(),
            "stats": mcp_registry.stats(),
        }
    ), 200


@loop_console_bp.route("/api/loop/mcp/servers", methods=["POST"])
@csrf_guard
def api_mcp_save():
    """Create/update an upstream MCP server. Body: server fields."""
    from modules.loop import mcp_registry

    data = _body()
    try:
        server = mcp_registry.save_server(data, discover=bool(data.get("discover", False)))
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    except Exception as exc:
        _log.warning("MCP save failed: %s", exc)
        return jsonify({"error": "MCP save failed"}), 500
    return jsonify({"server": server}), 201


@loop_console_bp.route("/api/loop/mcp/delete", methods=["POST"])
@csrf_guard
def api_mcp_delete():
    """Delete one MCP server. Body: ``{"id"}``."""
    from modules.loop import mcp_registry

    server_id = str(_body().get("id", "") or "").strip()
    if not server_id:
        return jsonify({"error": "id is required"}), 400
    return jsonify({"deleted": mcp_registry.remove_server(server_id)}), 200


@loop_console_bp.route("/api/loop/mcp/servers/<server_id>/toggle", methods=["POST"])
@csrf_guard
def api_mcp_toggle(server_id: str):
    """Enable or disable one MCP server."""
    from modules.loop import mcp_registry

    enabled = bool(_body().get("enabled", True))
    server = mcp_registry.set_enabled(server_id, enabled)
    if server is None:
        return jsonify({"error": "unknown server"}), 404
    return jsonify({"server": server}), 200


@loop_console_bp.route("/api/loop/mcp/servers/<server_id>/discover", methods=["POST"])
@csrf_guard
def api_mcp_discover(server_id: str):
    """Discover and cache tools from one upstream MCP server."""
    from modules.loop import mcp_registry

    try:
        result = mcp_registry.discover_server(server_id, force=bool(_body().get("force", True)))
    except KeyError:
        return jsonify({"error": "unknown server"}), 404
    except mcp_registry.MCPError as exc:
        detail = str(exc)[:400]
        return jsonify({"error": detail}), 502
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/mcp/discover", methods=["POST"])
@csrf_guard
def api_mcp_discover_all():
    """Discover all enabled MCP servers."""
    from modules.loop import mcp_registry

    return jsonify({"results": mcp_registry.discover_all(force=bool(_body().get("force", False)))}), 200


@loop_console_bp.route("/api/loop/mcp/tools", methods=["GET"])
def api_mcp_tools():
    """Return cached MCP tools for one server or all enabled servers."""
    from modules.loop import mcp_registry

    server_id = str(request.args.get("server", "") or "").strip()
    return jsonify({"tools": mcp_registry.cached_tools(server_id), "server": server_id}), 200


@loop_console_bp.route("/api/loop/mcp/call", methods=["POST"])
@csrf_guard
def api_mcp_call():
    """Invoke one cached/upstream MCP tool. Body: server/tool/arguments."""
    from modules.loop import mcp_registry

    data = _body()
    server_id = str(data.get("server", "") or "").strip()
    tool = str(data.get("tool", "") or "").strip()
    if not server_id or not tool:
        return jsonify({"error": "server and tool are required"}), 400
    try:
        result = mcp_registry.call_tool(
            server_id, tool, data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
        )
    except KeyError:
        return jsonify({"error": "unknown server"}), 404
    except mcp_registry.MCPError as exc:
        detail = str(exc)[:400]
        return jsonify({"error": detail}), 502
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/task/<task_id>/wire/<digest>", methods=["GET"])
def api_task_wire(task_id: str, digest: str):
    """Return the full raw output captured for one traffic digest."""
    from modules import wire_capture
    from modules.lazy_loop import TrafficLog

    try:
        traffic = TrafficLog(task_id)
        wire = traffic.wire(digest)
        if wire is None:
            return jsonify({"error": "wire output not found"}), 404
        truncated = False
        try:
            truncated = bool(wire_capture.WireStore(task_id).truncated(digest))
        except Exception:
            truncated = False
        if str(request.args.get("download", "") or "").lower() in ("1", "true", "yes"):
            return Response(
                wire,
                mimetype="text/plain; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{digest}.txt"'},
            )
        import hashlib

        return jsonify(
            {
                "task_id": task_id,
                "digest": digest,
                "bytes": len(wire.encode("utf-8", errors="replace")),
                "sha256": hashlib.sha256(wire.encode("utf-8", errors="replace")).hexdigest(),
                "truncated": truncated,
                "wire": wire[:200000],
                "wire_chars": len(wire),
            }
        ), 200
    except Exception as exc:
        _log.warning("wire capture read failed: %s", exc)
        return jsonify({"error": "wire capture unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/evidence/blobs", methods=["GET"])
def api_evidence_blobs(task_id: str):
    """List content-addressed evidence blobs for one task."""
    from modules.loop import evidence_blobs

    finding_id = _int_query("finding", 0, 0, 10_000_000)
    kind = str(request.args.get("kind", "") or "").strip()
    return jsonify(
        {
            "blobs": evidence_blobs.list_blobs(
                task_id, finding_id=finding_id, kind=kind, limit=_int_query("limit", 200, 1, 1000)
            ),
            "stats": evidence_blobs.stats(task_id),
            "task": task_id,
        }
    ), 200


@loop_console_bp.route("/api/loop/task/<task_id>/evidence/blobs", methods=["POST"])
@csrf_guard
def api_evidence_blobs_put(task_id: str):
    """Store one raw evidence blob. Body: text (or base64), kind, finding_id."""
    import base64

    from modules.loop import evidence_blobs

    data = _body()
    raw_value = data.get("text", data.get("body", ""))
    if data.get("base64"):
        try:
            raw_value = base64.b64decode(str(data.get("base64_b64", data.get("base64", "")) or ""), validate=True)
        except Exception:
            return jsonify({"error": "invalid base64 body"}), 400
    if not str(raw_value or ""):
        return jsonify({"error": "text or body is required"}), 400
    try:
        record = evidence_blobs.put(
            task_id,
            raw_value,
            kind=str(data.get("kind", "raw") or "raw"),
            content_type=str(data.get("content_type", "") or ""),
            source=str(data.get("source", "operator") or "operator"),
            finding_id=int(data.get("finding_id", 0) or 0),
            expected_sha256=str(data.get("sha256", "") or ""),
            meta=data.get("meta") if isinstance(data.get("meta"), dict) else {},
        )
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    return jsonify({"blob": record}), 201


@loop_console_bp.route("/api/loop/task/<task_id>/evidence/blobs/<sha256>", methods=["GET"])
def api_evidence_blob_detail(task_id: str, sha256: str):
    """Return one blob's metadata and a bounded verified chunk."""
    from modules.loop import evidence_blobs

    if str(request.args.get("raw", "") or "").lower() in ("1", "true", "yes"):
        result = evidence_blobs.fetch(task_id, sha256)
        if result is None:
            return jsonify({"error": "blob not found"}), 404
        return Response(
            result["data"],
            mimetype=str(result["metadata"].get("content_type", "") or "application/octet-stream"),
            headers={"Content-Disposition": f'attachment; filename="{sha256[:16]}.bin"'},
        )
    record = evidence_blobs.metadata(task_id, sha256)
    if record is None:
        return jsonify({"error": "blob not found"}), 404
    try:
        chunk = evidence_blobs.read(
            task_id,
            sha256,
            offset=_int_query("offset", 0, 0, 100_000_000),
            length=_int_query("length", 8192, 1, evidence_blobs.MAX_BLOB_BYTES),
        )
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 409
    return jsonify({"metadata": record, "chunk": chunk, "verify": evidence_blobs.verify(sha256)}), 200


@loop_console_bp.route("/api/loop/task/<task_id>/evidence/blobs/<sha256>/verify", methods=["POST"])
@csrf_guard
def api_evidence_blob_verify(task_id: str, sha256: str):
    """Verify one evidence blob's checksum."""
    from modules.loop import evidence_blobs

    return jsonify(evidence_blobs.verify(sha256)), 200


@loop_console_bp.route("/api/loop/task/<task_id>/evidence/blobs/<sha256>/link", methods=["POST"])
@csrf_guard
def api_evidence_blob_link(task_id: str, sha256: str):
    """Link one existing evidence blob to a finding."""
    from modules.loop import evidence_blobs

    data = _body()
    try:
        record = evidence_blobs.link_finding(task_id, sha256, int(data.get("finding_id", 0) or 0))
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    except KeyError:
        return jsonify({"error": "blob not found"}), 404
    return jsonify({"blob": record}), 200


@loop_console_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>/bundle", methods=["GET"])
def api_finding_bundle(task_id: str, finding_id: int):
    """Return the complete per-finding report bundle."""
    from modules.loop import report_bundles

    try:
        bundle = report_bundles.finding_bundle(task_id, finding_id)
    except KeyError:
        return jsonify({"error": "unknown finding"}), 404
    if str(request.args.get("download", "") or "").lower() in ("1", "true", "yes"):
        return Response(
            json.dumps(bundle, ensure_ascii=False, indent=2, default=str),
            mimetype="application/json",
            headers={"Content-Disposition": f'attachment; filename="finding_{task_id}_{finding_id}_bundle.json"'},
        )
    return jsonify(bundle), 200


@loop_console_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>/bundle/export", methods=["POST"])
@csrf_guard
def api_finding_bundle_export(task_id: str, finding_id: int):
    """Export one finding bundle JSON file under the loop store."""
    from modules.loop import report_bundles

    try:
        manifest = report_bundles.export_bundle(task_id, finding_id)
    except KeyError:
        return jsonify({"error": "unknown finding"}), 404
    return jsonify(manifest), 201


@loop_console_bp.route("/api/loop/task/<task_id>/clock", methods=["GET"])
def api_task_clock(task_id: str):
    """Return the clamped run budget derived from the task deadline."""
    from modules.loop.deadline import clamp_run_budget

    try:
        own = float(request.args.get("own", "0") or 0.0)
    except (TypeError, ValueError):
        own = 0.0
    return jsonify(clamp_run_budget(_engine().store, task_id, own)), 200


# --------------------------------------------------------------------------
# Overview / config
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/console/overview", methods=["GET"])
def api_console_overview():
    """Return aggregate counters for the Loop Console landing page."""
    try:
        engine = _engine()
        tasks = engine.list_tasks()
        pending = 0
        try:
            from modules.chain_approval import PendingStore

            pending = len(PendingStore().list("pending"))
        except Exception:
            pending = 0
        return (
            jsonify(
                {
                    "tasks": len(tasks),
                    "running": sum(1 for t in tasks if str(t.get("status", "")) == "running"),
                    "paused": sum(1 for t in tasks if str(t.get("status", "")) == "paused"),
                    "findings": sum(int(t.get("findings", 0) or 0) for t in tasks),
                    "pending_approvals": pending,
                }
            ),
            200,
        )
    except Exception as exc:
        _log.warning("overview unavailable: %s", exc)
        return jsonify({"error": "overview unavailable"}), 500


@loop_console_bp.route("/api/loop/config", methods=["GET"])
def api_loop_config():
    """Return the loop engine mode and the editable mode catalogue."""
    from modules.lazy_loop import LOOP_ENGINE_MODES, loop_engine_mode

    return jsonify({"loop_engine": loop_engine_mode(), "modes": list(LOOP_ENGINE_MODES)}), 200


@loop_console_bp.route("/api/loop/config", methods=["POST"])
@csrf_guard
def api_loop_config_set():
    """Set the loop engine mode (``harness`` or ``classic``).

    Body: ``{"loop_engine": "harness|classic"}``.
    """
    from modules.lazy_loop import LOOP_ENGINE_MODES

    mode = str(_body().get("loop_engine", "") or "").strip().lower()
    if mode not in LOOP_ENGINE_MODES:
        return jsonify({"error": "loop_engine must be harness or classic"}), 400
    try:
        from utils import lazyown_set_config

        lazyown_set_config("loop_engine", mode)
    except Exception as exc:
        _log.warning("config write failed: %s", exc)
        return jsonify({"error": "config write failed"}), 500
    return jsonify({"loop_engine": mode}), 200


# --------------------------------------------------------------------------
# Task detail
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/external-agents", methods=["GET"])
def api_loop_external_agents():
    """Return the non-secret external-agent configuration and process status."""
    from modules import external_service, orchestrator_config

    profile = str(request.args.get("profile", "external_agent") or "external_agent").strip() or "external_agent"
    config = orchestrator_config.external_agents_config(profile)
    try:
        state = external_service.status(profile)
    except Exception as exc:
        state = {"ok": False, "running": False, "error": str(exc)[:200]}
    return jsonify({"config": config, "status": state}), 200


@loop_console_bp.route("/api/loop/external-agents/action", methods=["POST"])
@csrf_guard
def api_loop_external_agents_action():
    """Run a bounded lifecycle action for the configured external agent.

    Body: ``{"profile": "...", "action": "status|start|stop|logs|doctor", "lines": 80}``.
    """
    from modules import external_service

    data = _body()
    profile = str(data.get("profile", "external_agent") or "external_agent").strip() or "external_agent"
    action = str(data.get("action", "status") or "status").strip().lower()
    try:
        if action == "status":
            result = external_service.status(profile)
        elif action == "start":
            result = external_service.run(profile)
        elif action == "stop":
            result = external_service.stop(profile)
        elif action == "logs":
            result = external_service.logs(profile, int(data.get("lines", 80) or 80))
        elif action == "doctor":
            result = external_service.doctor(profile)
        else:
            return jsonify({"error": "unsupported external-agent action"}), 400
    except Exception as exc:
        detail = str(exc)[:240]
        return jsonify({"error": detail}), 400
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/skill-gaps", methods=["GET"])
def api_skill_gaps():
    """Return the aggregated unresolved-skill backlog."""
    from modules.loop import skill_usage

    try:
        limit = int(request.args.get("limit", 50) or 50)
    except (TypeError, ValueError):
        limit = 50
    return jsonify({"gaps": skill_usage.gaps(limit), "summary": skill_usage.summary()}), 200


@loop_console_bp.route("/api/loop/skill-usage", methods=["GET"])
def api_skill_usage():
    """Return recent explicit skill requests."""
    from modules.loop import skill_usage

    try:
        limit = int(request.args.get("limit", 50) or 50)
    except (TypeError, ValueError):
        limit = 50
    return jsonify({"rows": skill_usage.rows(limit), "summary": skill_usage.summary()}), 200


@loop_console_bp.route("/api/loop/task/<task_id>/questions", methods=["GET"])
def api_task_questions(task_id: str):
    """Return the task's operator questions with browser-sync status."""
    from modules.loop import operator_questions

    store = operator_questions.OperatorQuestionStore()
    try:
        from modules import orchestrator_config

        timeout = int(orchestrator_config.loop_intel_config("ask_operator").get("timeout_sec", 900) or 900)
    except Exception:
        timeout = 900
    store.expire(timeout)
    rows = []
    for item in store.list(task_id):
        row = dict(item)
        row["browser_sync"] = operator_questions.browser_status(str(item.get("url", "")))
        rows.append(row)
    return jsonify({"questions": rows}), 200


@loop_console_bp.route("/api/loop/task/<task_id>/questions/<question_id>/answer", methods=["POST"])
@csrf_guard
def api_task_question_answer(task_id: str, question_id: str):
    """Answer one operator question and reopen its intent."""
    from modules.loop import operator_questions

    item = operator_questions.OperatorQuestionStore().get(question_id)
    if item is None or str(item.get("task_id", "")) != task_id:
        return jsonify({"error": "question not found"}), 404
    body = request.get_json(silent=True) or {}
    try:
        result = operator_questions.answer_question(
            question_id,
            str(body.get("text", "") or ""),
            actor="c2",
            require_browser_sync=bool(body.get("browser", False)),
        )
    except KeyError:
        return jsonify({"error": "question not found"}), 404
    except ValueError as exc:
        return jsonify({"error": "invalid answer"}), 400
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/task/<task_id>/questions/<question_id>/cancel", methods=["POST"])
@csrf_guard
def api_task_question_cancel(task_id: str, question_id: str):
    """Cancel one pending operator question."""
    from modules.loop import operator_questions

    store = operator_questions.OperatorQuestionStore()
    item = store.get(question_id)
    if item is None or str(item.get("task_id", "")) != task_id:
        return jsonify({"error": "question not found"}), 404
    try:
        return jsonify({"question": store.cancel(question_id, actor="c2")}), 200
    except (KeyError, ValueError) as exc:
        return jsonify({"error": "invalid cancel request"}), 400


@loop_console_bp.route("/api/loop/task/<task_id>/outcome", methods=["GET"])
def api_task_outcome(task_id: str):
    """Return the task's production and cost baseline."""
    from modules.loop import task_outcome

    try:
        return jsonify(task_outcome.build(task_id)), 200
    except Exception as exc:
        _log.warning("outcome unavailable: %s", exc)
        return jsonify({"error": "outcome unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/lessons", methods=["GET"])
def api_task_lessons(task_id: str):
    """Return stored terminal-task lessons and the active mode."""
    from modules.loop import lessons

    try:
        limit = int(request.args.get("limit", 20) or 20)
    except (TypeError, ValueError):
        limit = 20
    try:
        return jsonify(lessons.payload(task_id, limit)), 200
    except Exception as exc:
        _log.warning("lessons unavailable: %s", exc)
        return jsonify({"error": "lessons unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/overview", methods=["GET"])
def api_task_overview(task_id: str):
    """Return the planner-facing overview plus coverage and findings."""
    try:
        return jsonify(_engine().graph_overview(task_id)), 200
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("overview unavailable: %s", exc)
        return jsonify({"error": "overview unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/graph", methods=["GET"])
def api_task_graph(task_id: str):
    """Return the ForceGraph-ready exploration graph plus context."""
    try:
        engine = _engine()
        graph = engine.loop_graph(task_id)
        graph["context"] = engine.graph_context(task_id)
        return jsonify(graph), 200
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("graph unavailable: %s", exc)
        return jsonify({"error": "graph unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/traces", methods=["GET"])
def api_task_traces(task_id: str):
    """Return worker traces for one task (optional ``q`` and ``limit``)."""
    query = str(request.args.get("q", "") or "")
    try:
        limit = int(request.args.get("limit", 80) or 80)
    except (TypeError, ValueError):
        limit = 80
    try:
        return jsonify({"traces": _engine().task_traces(task_id, query=query, limit=limit)}), 200
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("traces unavailable: %s", exc)
        return jsonify({"error": "traces unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>", methods=["GET"])
def api_finding_detail(task_id: str, finding_id: int):
    """Return one finding's node detail, evidence and linked traffic."""
    try:
        from modules.lazy_loop import ExplorationGraph, TrafficLog

        detail = _engine().task_node_detail(task_id, finding_id)
        graph = ExplorationGraph(task_id)
        traffic = TrafficLog(task_id)
        refs = traffic.evidence(finding_id, graph)
        evidence = []
        for ref in refs:
            digest = str((ref or {}).get("digest", ""))
            record = traffic.get(digest) or {}
            evidence.append(
                {
                    "digest": digest,
                    "role": str((ref or {}).get("role", "supporting")),
                    "note": str((ref or {}).get("note", "")),
                    "command": str(record.get("command", ""))[:2000],
                    "preview": str(record.get("preview", ""))[:2000],
                    "ts": record.get("ts", 0.0),
                }
            )
        try:
            from modules.loop import report_bundles

            meta = (detail or {}).get("meta") or detail or {}
            freshness = report_bundles.stale_report(meta if isinstance(meta, dict) else {})
        except Exception:
            freshness = {"stale": False, "warning": ""}
        return jsonify(
            {
                "finding": detail,
                "evidence": evidence,
                "report_stale": freshness,
                "stale_warning": freshness.get("warning", ""),
            }
        ), 200
    except KeyError:
        return jsonify({"error": "unknown finding or task"}), 404
    except Exception as exc:
        _log.warning("finding detail unavailable: %s", exc)
        return jsonify({"error": "finding detail unavailable"}), 500


def _retest_gate(task_id: str):
    """Build the authorization gate for a C2-triggered retest replay.

    The console must never replay a finding the CLI would refuse: every
    command passes the task guard and the operator payload scope first.

    Args:
        task_id: Loop task the finding belongs to.

    Returns:
        Callable ``(command) -> refusal``; empty means authorized.
    """

    def _gate(command: str) -> str:
        try:
            from modules.lazy_loop import Guard

            decision = Guard(task_id).check("retest", command, source="retest")
        except Exception as exc:
            return f"guard unavailable: {exc}"
        if str(decision.get("action", "")) != "allow":
            return f"guard {decision.get('action')}: {decision.get('reason', '')}"
        from core.command_scope import payload_scope_refusal

        return payload_scope_refusal(command)

    return _gate


@loop_console_bp.route("/api/loop/task/<task_id>/findings/<int:finding_id>/retest", methods=["POST"])
@csrf_guard
def api_finding_retest(task_id: str, finding_id: int):
    """Replay one finding's evidence to a verdict.

    Body: ``{"note": ""}``.
    """
    try:
        from modules.loop import finding_workflow

        notes = str(_body().get("note", _body().get("notes", "")) or "")
        stored = finding_workflow.start_retest(task_id, finding_id, notes=notes)
        out = dict(stored.get("result") or {})
        out["record"] = stored.get("retest")
        return jsonify({"retest": out}), 200
    except KeyError:
        return jsonify({"error": "unknown finding"}), 404
    except Exception as exc:
        _log.warning("retest failed: %s", exc)
        return jsonify({"error": "retest failed"}), 500


# --------------------------------------------------------------------------
# Assets / coverage
# --------------------------------------------------------------------------


def _asset_row(node) -> dict:
    """Serialize one asset node for the JSON surface."""
    return {
        "asset_id": int(getattr(node, "asset_id", 0)),
        "kind": str(getattr(node, "kind", "")),
        "value": str(getattr(node, "value", "")),
        "parent_id": int(getattr(node, "parent_id", 0) or 0),
        "tested": bool(getattr(node, "tested", False)),
        "meta": dict(getattr(node, "meta", {}) or {}),
    }


@loop_console_bp.route("/api/loop/assets", methods=["GET"])
def api_assets():
    """Return the asset graph (optional ``kind`` and ``q`` filters)."""
    try:
        from modules.lazy_loop import AssetGraph

        kind = str(request.args.get("kind", "") or "")
        query = str(request.args.get("q", "") or "").strip().lower()
        dsl = str(request.args.get("dsl", "") or "").strip()
        rows = [_asset_row(n) for n in AssetGraph().list(kind)]
        if dsl:
            from modules.loop import asset_dsl

            try:
                rows = asset_dsl.filter_rows(rows, dsl)
            except ValueError as exc:
                detail = str(exc)
                return jsonify({"error": detail}), 400
        elif query:
            rows = [r for r in rows if query in r["value"].lower() or query in r["kind"].lower()]
        return jsonify({"assets": rows, "total": len(rows)}), 200
    except Exception as exc:
        _log.warning("assets unavailable: %s", exc)
        return jsonify({"error": "assets unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/coverage", methods=["GET"])
def api_task_coverage(task_id: str):
    """Return task-scoped coverage and untested assets."""
    try:
        from modules.lazy_loop import AssetGraph, ExplorationGraph

        engine = _engine()
        overview = engine.graph_overview(task_id)
        record = engine.store.get(task_id) or {}
        graph = ExplorationGraph(task_id)
        assets = AssetGraph()
        try:
            from modules.loop import problem_domains

            domain_matrix = problem_domains.overview(task_id, graph, assets, engine.store)
        except Exception:
            domain_matrix = {}
        return (
            jsonify(
                {
                    "coverage": overview.get("coverage", {}),
                    "untested": [_asset_row(n) for n in assets.untested_for(graph, record.get("scope", []), 50)],
                    "scope": record.get("scope", []),
                    "problem_domains": domain_matrix,
                }
            ),
            200,
        )
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("coverage unavailable: %s", exc)
        return jsonify({"error": "coverage unavailable"}), 500


# --------------------------------------------------------------------------
# Task plan, capabilities, web, identity, objectives
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/task/<task_id>/plan", methods=["GET"])
def api_loop_task_plan(task_id: str):
    """Return the planner view for one loop task."""
    try:
        return jsonify(_loop_service().task_plan(str(task_id))), 200
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("task plan unavailable: %s", exc)
        return jsonify({"error": "task plan unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/capabilities", methods=["GET"])
def api_loop_task_capabilities(task_id: str):
    """Return the capability ledger for one loop task."""
    try:
        return jsonify(_loop_service().task_capabilities(str(task_id))), 200
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("task capabilities unavailable: %s", exc)
        return jsonify({"error": "task capabilities unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/web", methods=["GET"])
def api_loop_task_web(task_id: str):
    """Return scoped web-facing assets for one loop task."""
    try:
        return jsonify(_loop_service().task_web(str(task_id))), 200
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("task web surface unavailable: %s", exc)
        return jsonify({"error": "task web surface unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/identity", methods=["GET"])
def api_loop_task_identity(task_id: str):
    """Return identity exchange evidence or diff two captured exchanges."""
    baseline = str(request.args.get("baseline", "") or "")
    comparison = str(request.args.get("comparison", "") or "")
    try:
        return jsonify(_loop_service().task_identity(str(task_id), baseline, comparison)), 200
    except KeyError as exc:
        return jsonify({"error": "unknown task"}), 404
    except (ValueError, PermissionError) as exc:
        return jsonify({"error": "invalid task request"}), 400
    except Exception as exc:
        _log.warning("task identity unavailable: %s", exc)
        return jsonify({"error": "task identity unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/objectives", methods=["GET"])
def api_loop_task_objectives(task_id: str):
    """Return graph goals and queued objectives for one loop task."""
    try:
        return jsonify(_loop_service().task_objectives(str(task_id))), 200
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("task objectives unavailable: %s", exc)
        return jsonify({"error": "task objectives unavailable"}), 500


# --------------------------------------------------------------------------
# Pivots, labs, experiments, flags and live engine stream
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/pivots", methods=["GET"])
def api_loop_pivots():
    """Return recorded pivot nodes, chains and next suggestion."""
    try:
        return jsonify(_loop_service().pivots()), 200
    except Exception as exc:
        _log.warning("loop pivots unavailable: %s", exc)
        return jsonify({"error": "pivots unavailable"}), 500


@loop_console_bp.route("/api/loop/labs", methods=["GET"])
def api_loop_labs():
    """Return the LazyBox labs and gyms catalogue."""
    try:
        return jsonify(_loop_service().labs()), 200
    except Exception as exc:
        _log.warning("loop labs unavailable: %s", exc)
        return jsonify({"error": "labs unavailable"}), 500


@loop_console_bp.route("/api/loop/apt-distil", methods=["GET"])
def api_loop_apt_distil():
    """Return scenario experience, prompt block and recent gym epochs.

    Query params: ``task`` (optional task scope), ``scenario``, ``edr`` and
    ``limit`` (recent epoch reports).

    Returns:
        JSON projection with ``summary``, ``block`` and ``epochs``.
    """
    task_id = _task()
    scenario = str(request.args.get("scenario", "") or "").strip()
    edr = str(request.args.get("edr", "") or "").strip()
    limit = _int_query("limit", 10, 1, 50)
    try:
        payload = _loop_service().apt_distil(task_id=task_id, scenario_key=scenario, edr_profile=edr, limit=limit)
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("apt_distil unavailable: %s", exc)
        return jsonify({"error": "apt_distil unavailable"}), 500
    return jsonify(payload), 200


@loop_console_bp.route("/api/loop/task/<task_id>/apt-distil", methods=["GET"])
def api_task_apt_distil(task_id: str):
    """Return scenario experience scoped to one task."""
    scenario = str(request.args.get("scenario", "") or "").strip()
    edr = str(request.args.get("edr", "") or "").strip()
    limit = _int_query("limit", 10, 1, 50)
    try:
        payload = _loop_service().task_apt_distil(str(task_id), scenario_key=scenario, edr_profile=edr, limit=limit)
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("task apt_distil unavailable: %s", exc)
        return jsonify({"error": "task apt_distil unavailable"}), 500
    return jsonify(payload), 200


@loop_console_bp.route("/api/loop/apt-distil/scan", methods=["POST"])
@csrf_guard
def api_apt_distil_scan():
    """Parse scan output and optionally apply it to one task graph.

    Body: ``{"format": "auto|nmap|httpx|nuclei|bbot", "text": "...",
    "target": "", "task": "", "apply": bool}``. Text is bounded to 2 MiB.
    """
    from modules.loop import scan_ingest

    data = _body()
    text = str(data.get("text", "") or "")
    if not text.strip():
        return jsonify({"error": "text is required"}), 400
    if len(text) > 2_000_000:
        return jsonify({"error": "text too large (2 MiB max)"}), 413
    fmt = str(data.get("format", "auto") or "auto").strip().lower()
    target = str(data.get("target", "") or "").strip()
    task_id = str(data.get("task", "") or "").strip()
    try:
        parsed = scan_ingest.parse_text(text, format_name=fmt, target=target)
    except ValueError as exc:
        return jsonify({"error": "invalid apt-distil request"}), 400
    applied = {}
    if task_id and bool(data.get("apply", True)):
        engine = _engine()
        if engine.store.get(task_id) is None:
            return jsonify({"error": "unknown task"}), 404
        try:
            applied = scan_ingest.apply_to_task(task_id, parsed)
        except Exception as exc:
            _log.warning("scan apply failed: %s", exc)
            return jsonify({"error": "scan apply failed"}), 500
    return (
        jsonify(
            {
                "format": parsed.get("format"),
                "assets": len(parsed.get("assets", []) or []),
                "facts": len(parsed.get("facts", []) or []),
                "findings": len(parsed.get("findings", []) or []),
                "applied": applied,
                "parsed": parsed,
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/gyms", methods=["GET"])
def api_loop_gyms():
    """Return the gym catalogue and recent persisted epoch reports."""
    from modules import redteam_gym
    from modules.apt_distil.epochs import recent_reports

    try:
        definitions = redteam_gym.reload_challenge_definitions()
    except Exception as exc:
        _log.warning("gym catalogue unavailable: %s", exc)
        definitions = {}
    rows = [
        {
            "id": str(row.get("id", key)),
            "name": str(row.get("name", "")),
            "scenario": str(row.get("scenario", "")),
            "chain": str(row.get("chain", "")),
            "objective": str(row.get("objective", "")),
            "difficulty": str(row.get("difficulty", "")),
        }
        for key, row in (definitions or {}).items()
        if isinstance(row, dict)
    ]
    return jsonify({"gyms": rows, "epochs": recent_reports(limit=_int_query("limit", 10, 1, 50))}), 200


@loop_console_bp.route("/api/loop/gyms/epochs", methods=["POST"])
@csrf_guard
def api_loop_gym_epochs():
    """Run a dry-run gym-epoch learning curve through the shared runner.

    Body: ``{"gym_id": "...", "count": 2}``. Live runs execute local chains
    and therefore stay on the CLI (``gym epochs <id> --target IP``); this
    route serves safe dry-run previews and persists the report.
    """
    from modules.apt_distil.epochs import run_gym_epochs

    data = _body()
    gym_id = str(data.get("gym_id", "") or "").strip()
    if not gym_id:
        return jsonify({"error": "gym_id is required"}), 400
    if bool(data.get("dry_run", True)) is False:
        return jsonify({"error": "live gym epochs must run from the CLI: gym epochs <id> --target IP"}), 400
    try:
        count = max(1, min(50, int(data.get("count", 3) or 3)))
    except (TypeError, ValueError):
        count = 3
    report = run_gym_epochs(gym_id, count=count, dry_run=True)
    if report.get("error"):
        return jsonify({"error": str(report["error"])}), 400
    return jsonify({"report": report}), 200


@loop_console_bp.route("/api/loop/experiments", methods=["GET"])
def api_loop_experiments():
    """Return recorded loop experiments (optional ``task`` and ``limit``)."""
    try:
        limit = _int_query("limit", 50, 1, 200)
        return jsonify(_loop_service().experiments(_task(), limit=limit)), 200
    except Exception as exc:
        _log.warning("loop experiments unavailable: %s", exc)
        return jsonify({"error": "experiments unavailable"}), 500


@loop_console_bp.route("/api/loop/flags", methods=["GET"])
def api_loop_flags():
    """Return captured flags (optional ``task`` and ``limit``)."""
    try:
        limit = _int_query("limit", 50, 1, 200)
        return jsonify(_loop_service().flags(_task(), limit=limit)), 200
    except Exception as exc:
        _log.warning("loop flags unavailable: %s", exc)
        return jsonify({"error": "flags unavailable"}), 500


@loop_console_bp.route("/api/loop/stream", methods=["GET"])
def api_loop_stream():
    """Stream loop engine events as SSE.

    Query parameters: ``after`` / ``after_id`` cursor, ``task``, ``kind``,
    ``follow=1`` for continuous polling, ``once=1`` for replay only,
    ``poll`` seconds (clamped) and ``max_sec`` duration. Defaults to one
    replay batch so plain JSON clients and tests never block; EventSource
    clients pass ``follow=1``.
    """
    last_event = str(request.headers.get("Last-Event-ID", "") or "")
    raw_after = request.args.get("after", request.args.get("after_id", last_event))
    try:
        after_id = max(0, int(str(raw_after or 0) or 0))
    except (TypeError, ValueError):
        after_id = 0
    follow = _bool_query("follow") and not _bool_query("once")
    try:
        poll_sec = float(request.args.get("poll", 0.5) or 0.5)
    except (TypeError, ValueError):
        poll_sec = 0.5
    try:
        max_sec = float(request.args.get("max_sec", 3600) or 3600)
    except (TypeError, ValueError):
        max_sec = 3600.0
    service = _loop_service()
    stream = _sse_stream(
        service,
        after_id=after_id,
        task_id=_task(),
        kind=str(request.args.get("kind", "") or "").strip(),
        follow=follow,
        once=not follow,
        poll_sec=poll_sec,
        max_sec=max_sec,
    )
    return Response(
        stream,
        status=200,
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# --------------------------------------------------------------------------
# Traffic
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/traffic/har", methods=["GET"])
def api_traffic_har():
    """Download recorded proxy exchanges as a HAR 1.2 document."""
    import json

    from modules.lazy_proxy import shared_recorder

    try:
        limit = int(request.args.get("limit", 0) or 0)
    except (TypeError, ValueError):
        limit = 0
    redact = str(request.args.get("redact", "1")).lower() not in ("0", "false", "no")
    task = str(request.args.get("task", "") or "")
    har = shared_recorder().build_har(limit=limit, task=task, redact=redact)
    filename = f"lazyown_traffic_{task or 'all'}.har"
    return Response(
        json.dumps(har, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@loop_console_bp.route("/api/loop/task/<task_id>/signals", methods=["GET"])
def api_task_signals(task_id: str):
    """Return deterministic passive traffic leads for one task."""
    try:
        limit = max(1, min(100, int(request.args.get("limit", "30") or 30)))
    except (TypeError, ValueError):
        limit = 30
    try:
        payload = _loop_service().task_signals(str(task_id), host=str(request.args.get("host", "") or ""), limit=limit)
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except Exception as exc:
        _log.warning("passive signals failed: %s", exc)
        return jsonify({"error": "passive signals unavailable"}), 500
    return jsonify(payload), 200


@loop_console_bp.route("/api/loop/task/<task_id>/chains", methods=["GET"])
def api_task_chains(task_id: str):
    """Return deterministic unlocked chains for one task."""
    try:
        payload = _loop_service().task_chains(str(task_id))
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    return jsonify(payload), 200


@loop_console_bp.route("/api/loop/task/<task_id>/traffic", methods=["GET"])
def api_task_traffic(task_id: str):
    """Return captured traffic records (optional ``q`` and ``limit``)."""
    from modules.lazy_loop import TrafficLog

    query = str(request.args.get("q", "") or "").strip()
    try:
        limit = int(request.args.get("limit", 100) or 100)
    except (TypeError, ValueError):
        limit = 100
    try:
        traffic = TrafficLog(task_id)
        rows = traffic.search(query, limit=limit) if query else traffic.read(limit)
        return jsonify({"traffic": rows}), 200
    except Exception as exc:
        _log.warning("traffic unavailable: %s", exc)
        return jsonify({"error": "traffic unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/traffic/<digest>", methods=["GET"])
def api_task_traffic_detail(task_id: str, digest: str):
    """Return one traffic record with its (possibly spilled) body."""
    from modules.lazy_loop import TrafficLog

    try:
        traffic = TrafficLog(task_id)
        record = traffic.get(digest)
        if record is None:
            return jsonify({"error": "record not found"}), 404
        body = traffic.recorder_body(digest)
        return jsonify({"record": record, "body": body}), 200
    except Exception as exc:
        _log.warning("record unavailable: %s", exc)
        return jsonify({"error": "record unavailable"}), 500


@loop_console_bp.route("/api/loop/task/<task_id>/traffic/<digest>/diff/<other>", methods=["GET"])
def api_task_traffic_diff(task_id: str, digest: str, other: str):
    """Compare two captured exchanges without returning credential values."""
    from modules.loop import identity_diff

    try:
        return jsonify(identity_diff.diff_task_identity(task_id, digest, other)), 200
    except KeyError as exc:
        return jsonify({"error": "unknown traffic record"}), 404
    except (ValueError, PermissionError) as exc:
        return jsonify({"error": "invalid traffic request"}), 400
    except Exception as exc:
        _log.warning("traffic diff unavailable: %s", exc)
        return jsonify({"error": "traffic diff unavailable"}), 500


# --------------------------------------------------------------------------
# Side questions / chat
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/side", methods=["GET"])
def api_side_questions():
    """Return side-question history and session names for a task."""
    task_id = _task()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    session = str(request.args.get("session", "") or "")
    try:
        limit = int(request.args.get("limit", 50) or 50)
    except (TypeError, ValueError):
        limit = 50
    try:
        from modules.lazy_loop import SideQuestions

        store = SideQuestions()
        return (
            jsonify(
                {
                    "history": store.history(task_id, session=session, limit=limit),
                    "sessions": store.sessions(task_id),
                }
            ),
            200,
        )
    except Exception as exc:
        _log.warning("side questions unavailable: %s", exc)
        return jsonify({"error": "side questions unavailable"}), 500


@loop_console_bp.route("/api/loop/side", methods=["POST"])
@csrf_guard
def api_side_question_ask():
    """Ask a bounded side question about one task.

    Body: ``{"task", "question", "session", "use_llm": false}``.
    """
    data = _body()
    task_id = str(data.get("task", "") or "").strip()
    question = str(data.get("question", "") or "").strip()
    if not task_id or not question:
        return jsonify({"error": "task and question are required"}), 400
    pool = None
    if bool(data.get("use_llm", False)):
        try:
            from modules.lazy_loop import LlmPool

            pool = LlmPool()
        except Exception:
            pool = None
    try:
        from modules.lazy_loop import SideQuestions

        result = SideQuestions().ask(
            task_id,
            question,
            pool=pool,
            session=str(data.get("session", "btw") or "btw"),
        )
        return jsonify(result), 200
    except Exception as exc:
        _log.warning("side question failed: %s", exc)
        return jsonify({"error": "side question failed"}), 500


@loop_console_bp.route("/api/loop/mentions", methods=["GET"])
def api_loop_mentions():
    """Search chat @-mention candidates by kind and literal query."""
    from dataclasses import asdict

    from modules import lazy_mentions

    try:
        page = lazy_mentions.search_mentions_page(
            str(request.args.get("kind", "") or ""),
            str(request.args.get("q", "") or ""),
            str(request.args.get("cursor", "") or ""),
        )
        return jsonify({"items": [asdict(item) for item in page.items], "next_cursor": page.next_cursor}), 200
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400


@loop_console_bp.route("/api/loop/chat/sessions", methods=["POST"])
@csrf_guard
def api_chat_sessions():
    """Pin, unpin, rename or clear one task conversation session."""
    from modules.lazy_loop import TaskChat

    data = _body()
    task_id = str(data.get("task", "") or "").strip()
    session = str(data.get("session", "") or "main").strip() or "main"
    action = str(data.get("action", "") or "pin").strip().lower()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    chat = TaskChat()
    if action == "delete":
        removed = chat.clear(task_id, session)
        return jsonify({"session": session, "removed": removed, "conversations": chat.conversations(task_id)}), 200
    if action == "pin":
        return jsonify(
            {
                "conversation": chat.update_conversation(task_id, session, pinned=bool(data.get("pinned", True))),
                "conversations": chat.conversations(task_id),
            }
        ), 200
    if action == "rename":
        return jsonify(
            {
                "conversation": chat.update_conversation(task_id, session, title=str(data.get("title", "") or "")),
                "conversations": chat.conversations(task_id),
            }
        ), 200
    return jsonify({"error": "unknown action"}), 400


@loop_console_bp.route("/api/loop/chat/upload", methods=["POST"])
@csrf_guard
def api_chat_upload():
    """Store one or more operator chat attachments safely."""
    from modules.loop import chat_uploads

    scope = str(request.form.get("scope") or request.args.get("scope") or "task").strip().lower()
    owner = str(request.form.get("id") or request.args.get("id") or request.form.get("task") or "").strip()
    if scope == "task" and owner:
        try:
            from modules.lazy_loop import TaskStore

            if TaskStore().get(owner) is None:
                return jsonify({"error": "task not found"}), 404
        except Exception as exc:
            _log.debug("chat upload task lookup failed: %s", exc)
    uploads = request.files.getlist("file")
    if not uploads:
        return jsonify({"error": "file is required"}), 400
    files = [(str(item.filename or ""), item.read(chat_uploads.MAX_FILE_BYTES + 1)) for item in uploads]
    try:
        attachments = chat_uploads.save_uploads(files, scope=scope, owner=owner or "staging")
        return jsonify({"attachments": attachments}), 200
    except Exception as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400


@loop_console_bp.route("/api/loop/chat", methods=["GET"])
def api_chat_log():
    """Return a task's chat turns and side-question sessions."""
    task_id = _task()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    session = str(request.args.get("session", "") or "")
    try:
        limit = int(request.args.get("limit", 50) or 50)
    except (TypeError, ValueError):
        limit = 50
    try:
        from modules.lazy_loop import SideQuestions, TaskChat

        chat = TaskChat()
        return (
            jsonify(
                {
                    "turns": chat.log(task_id, limit=limit, session=session),
                    "sessions": chat.sessions(task_id),
                    "conversations": chat.conversations(task_id),
                    "side_sessions": SideQuestions().sessions(task_id),
                }
            ),
            200,
        )
    except Exception as exc:
        _log.warning("chat unavailable: %s", exc)
        return jsonify({"error": "chat unavailable"}), 500


@loop_console_bp.route("/api/loop/chat", methods=["POST"])
@csrf_guard
def api_chat_send():
    """Send an operator message and optionally steer the task.

    Body: ``{"task", "message", "session", "hint", "intent", "goals"}``.
    ``hint`` adds a planner hint; ``intent`` injects an intent summary;
    ``goals`` is a list of ``{"text", "vulnclass"}`` objectives.
    """
    data = _body()
    task_id = str(data.get("task", "") or "").strip()
    message = str(data.get("message", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    applied: list[str] = []
    try:
        from modules.lazy_loop import TaskChat

        engine = _engine()
        if data.get("hint"):
            engine.add_hint(task_id, str(data.get("hint"))[:500])
            applied.append("hint")
        if data.get("intent"):
            node = engine.add_intent(task_id, str(data.get("intent"))[:300])
            applied.append(f"intent:{node.node_id}")
        goals = data.get("goals")
        if isinstance(goals, list) and goals:
            created = engine.set_goals(task_id, [g for g in goals if isinstance(g, dict)])
            applied.append(f"goals:{len(created)}")
        answer = ""
        if message:
            from modules import lazy_mentions

            composed = lazy_mentions.compose_message(message)
            result = TaskChat().say(task_id, composed, pool=None, session=str(data.get("session", "main") or "main"))
            answer = str(result.get("answer", ""))
    except KeyError:
        return jsonify({"error": "unknown task"}), 404
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    except Exception as exc:
        _log.warning("chat failed: %s", exc)
        return jsonify({"error": "chat failed"}), 500
    return jsonify({"answer": answer, "applied": applied}), 200


# --------------------------------------------------------------------------
# Templates / categories / companies / archives
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/templates", methods=["GET"])
def api_templates():
    """Return every saved goal template."""
    from modules.loop.stores import TaskTemplate

    return jsonify({"templates": TaskTemplate().list()}), 200


@loop_console_bp.route("/api/loop/templates", methods=["POST"])
@csrf_guard
def api_templates_set():
    """Add or remove a goal template.

    Body: ``{"action": "add|remove", "name", "goal"}``.
    """
    from modules.loop.stores import TaskTemplate

    data = _body()
    name = str(data.get("name", "") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    store = TaskTemplate()
    if str(data.get("action", "add")) == "remove":
        return jsonify({"removed": store.remove(name)}), 200
    item = store.add(name, str(data.get("goal", "") or ""))
    return jsonify({"template": item}), 201


@loop_console_bp.route("/api/loop/categories", methods=["GET"])
def api_categories():
    """Return task→category labels."""
    from modules.loop.stores import TaskCategory

    category = str(request.args.get("category", "") or "")
    store = TaskCategory()
    return jsonify({"categories": store.list(category), "named": store.named()}), 200


@loop_console_bp.route("/api/loop/categories", methods=["POST"])
@csrf_guard
def api_categories_set():
    """Label one task. Body: ``{"task", "category"}``."""
    from modules.loop.stores import TaskCategory

    data = _body()
    task_id = str(data.get("task", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    return jsonify({"category": TaskCategory().set(task_id, str(data.get("category", "") or ""))}), 200


@loop_console_bp.route("/api/loop/companies", methods=["GET"])
def api_companies():
    """Return the registered company asset ranges with asset counts."""
    from modules.loop import asset_admin

    return jsonify({"companies": asset_admin.list_companies()}), 200


@loop_console_bp.route("/api/loop/companies", methods=["POST"])
@csrf_guard
def api_companies_set():
    """Register a company. Body: ``{"name", "scope"}``."""
    from modules.loop import asset_admin

    data = _body()
    try:
        return jsonify({"company": asset_admin.create_company(data)}), 201
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400


@loop_console_bp.route("/api/loop/archives", methods=["GET"])
def api_archives():
    """Return saved task archives and aggregate stats."""
    from modules.lazy_loop import TaskArchive

    store = TaskArchive()
    return jsonify({"archives": store.list(), "stats": store.stats()}), 200


@loop_console_bp.route("/api/loop/archives", methods=["POST"])
@csrf_guard
def api_archives_save():
    """Snapshot one task into the archive vault. Body: ``{"task"}``."""
    from modules.lazy_loop import TaskArchive

    task_id = str(_body().get("task", "") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    try:
        return jsonify({"archive": TaskArchive().save(task_id)}), 201
    except Exception as exc:
        _log.warning("archive failed: %s", exc)
        return jsonify({"error": "archive failed"}), 500


@loop_console_bp.route("/api/loop/archives/restore", methods=["POST"])
@csrf_guard
def api_archives_restore():
    """Restore an archive as a new task. Body: ``{"path"}``."""
    from modules.lazy_loop import TaskArchive

    try:
        path = _archive_path(str(_body().get("path", "") or ""))
        new_task = TaskArchive().restore(str(path))
        return jsonify({"task_id": new_task}), 201
    except ValueError:
        return jsonify({"error": "invalid archive path"}), 400
    except Exception as exc:
        _log.warning("restore failed: %s", exc)
        return jsonify({"error": "restore failed"}), 500


# --------------------------------------------------------------------------
# Prompts / wrap-up
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/prompts", methods=["GET"])
def api_prompts():
    """Return defaults, overrides, effective bodies and the full prompt catalogue."""
    from modules.loop import harness_prompts, loop_prompts, prompt_store

    snap = prompt_store.snapshot()
    agents = []
    for agent in prompt_store.AGENT_KEYS:
        override = prompt_store.override(agent)
        agents.append(
            {
                "agent": agent,
                "default": harness_prompts.render_default(agent),
                "override": override,
                "effective": harness_prompts.effective(agent),
            }
        )
    wrapups = []
    for agent in prompt_store.AGENT_KEYS:
        for family in prompt_store.WRAPUP_FAMILIES:
            override = prompt_store.wrapup_override(agent, family)
            default = harness_prompts.wrapup_prompt(agent, family)
            wrapups.append(
                {
                    "agent": agent,
                    "family": family,
                    "default": default,
                    "override": override,
                    "effective": override or default,
                }
            )
    catalog = loop_prompts.catalog()
    preview_id = str(request.args.get("preview", "") or "").strip()
    preview = None
    if preview_id:
        try:
            preview = loop_prompts.preview(preview_id)
        except ValueError:
            return jsonify({"error": "unknown prompt id"}), 404
    return (
        jsonify(
            {
                "agents": agents,
                "wrapups": wrapups,
                "catalog": catalog,
                "preview": preview,
                "store": snap,
                "document": loop_prompts.document_info(),
                "manifest": loop_prompts.active_manifest(),
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/prompts/versions", methods=["GET"])
def api_prompt_versions():
    """Return immutable prompt revisions for one id or the whole catalog."""
    from modules.loop import loop_prompts, prompt_store

    prompt_id = str(request.args.get("prompt_id", "") or "").strip()
    try:
        limit = int(request.args.get("limit", 50) or 50)
    except (TypeError, ValueError):
        limit = 50
    rows = loop_prompts.versions(prompt_id, limit=limit)
    return (
        jsonify(
            {
                "prompt_id": prompt_id,
                "versions": rows,
                "current_version": prompt_store.current_version(prompt_id) if prompt_id else 0,
                "document": loop_prompts.document_info(),
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/prompts", methods=["POST"])
@csrf_guard
def api_prompts_set():
    """Store, clear or preview one prompt override.

    Body forms:
    - ``{"prompt_id": "...", "text": "...", "action": "set|clear|preview"}``
    - legacy ``{"kind": "prompt|wrapup", "agent", "family", "text"}``.
    """
    from modules.loop import loop_prompts, prompt_store

    data = _body()
    action = str(data.get("action", "set") or "set").strip().lower()
    prompt_id = str(data.get("prompt_id", "") or data.get("id", "") or "").strip()
    if prompt_id:
        try:
            if action == "preview":
                return jsonify(loop_prompts.preview(prompt_id)), 200
            if action == "clear":
                return jsonify({"prompt_id": prompt_id, "cleared": loop_prompts.clear_override(prompt_id)}), 200
            if action == "restore":
                version_number = int(data.get("version", 0) or 0)
                result = loop_prompts.restore_version(prompt_id, version_number)
                return jsonify(result), 200
            source = str(data.get("source", "flask") or "flask")[:120]
            note = str(data.get("note", "") or "")[:240]
            result = loop_prompts.set_override(
                prompt_id,
                str(data.get("text", "") or ""),
                source=source,
                note=note,
            )
        except (ValueError, TypeError) as exc:
            detail = str(exc)[:240]
            return jsonify({"error": detail}), 400
        return jsonify(result), 200
    agent = str(data.get("agent", "") or "").strip()
    if not agent:
        return jsonify({"error": "agent or prompt_id is required"}), 400
    kind = str(data.get("kind", "prompt") or "prompt")
    try:
        source = str(data.get("source", "flask") or "flask")[:120]
        note = str(data.get("note", "") or "")[:240]
        if kind == "wrapup":
            result = prompt_store.set_wrapup(
                agent,
                str(data.get("family", "per_run") or "per_run"),
                str(data.get("text", "") or ""),
                source=source,
                note=note,
            )
        else:
            result = prompt_store.set_override(
                agent, str(data.get("text", "") or ""), source=source, note=note
            )
    except ValueError:
        return jsonify({"error": "invalid prompt payload"}), 400
    return jsonify(result), 200


@loop_console_bp.route("/api/loop/affinity", methods=["GET"])
def api_loop_affinity():
    """Return the provider session-affinity policy preview."""
    from modules import session_affinity

    return jsonify(session_affinity.preview()), 200


@loop_console_bp.route("/api/loop/bedrock-gateway", methods=["GET"])
def api_loop_bedrock_gateway():
    """Return the redacted Bedrock gateway configuration."""
    from core.config import load_payload
    from modules.bedrock_gateway import BedrockGatewayError, gateway_config

    try:
        config = gateway_config(load_payload())
    except BedrockGatewayError as exc:
        return jsonify({"error": "invalid bedrock gateway request"}), 400
    if config is None:
        return jsonify({"configured": False}), 200
    return (
        jsonify(
            {
                "configured": True,
                "url": config.base_url,
                "model": config.model,
                "token_set": bool(config.token),
                "headers": sorted(config.headers),
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/scopesentry/sync", methods=["POST"])
@loop_console_bp.route("/api/sync/scopesentry/sync", methods=["POST"])
@csrf_guard
def api_loop_scopesentry_sync():
    """Sync ScopeSentry ASM assets into the shared asset graph."""
    from core.config import load_payload
    from modules import scopesentry_sync

    try:
        config = scopesentry_sync.sentry_config(load_payload())
    except scopesentry_sync.ScopeSentryError as exc:
        return jsonify({"error": "invalid scopesentry request"}), 400
    if not config.url:
        return jsonify({"error": "scopesentry_url is not configured"}), 400
    body = _body()
    tool = str(body.get("tool", "") or "")
    arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
    try:
        summary = scopesentry_sync.sync(config, _engine().assets, tool=tool, arguments=arguments)
    except scopesentry_sync.ScopeSentryError as exc:
        return jsonify({"error": "scopesentry sync failed"}), 502
    return jsonify(summary), 200


# --------------------------------------------------------------------------
# Intercept / guard
# --------------------------------------------------------------------------


@loop_console_bp.route("/api/loop/intercept", methods=["GET"])
def api_intercept():
    """Return guard rules, judge config, audit stats and pending asks."""
    from modules.lazy_loop import Guard, InterceptQueue

    task_id = _task()
    guard = Guard(task_id)
    queue = InterceptQueue(task_id)
    return (
        jsonify(
            {
                "rules": guard.list_rules(),
                "judge": dict(guard.judge),
                "stats": guard.stats(),
                "audit": guard.audit(limit=50),
                "pending": queue.pending(),
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/intercept/rules", methods=["POST"])
@loop_console_bp.route("/api/intercept/rules", methods=["POST"])
@csrf_guard
def api_intercept_rules():
    """Add, remove or configure intercept rules.

    Body: ``{"action": "add|remove|judge", ...}``.
    """
    from modules.lazy_loop import Guard
    from modules.loop import intercept_admin

    data = _body()
    task_id = str(data.get("task", "") or "").strip()
    guard = Guard(task_id)
    action = str(data.get("action", "add") or "add").strip().lower()
    try:
        if action == "remove":
            if data.get("id") is not None:
                removed = guard.delete_rule(data.get("id"))
            else:
                removed = guard.remove_rule(str(data.get("pattern", "") or ""))
            return jsonify({"removed": removed}), 200
        if action == "update":
            rule = intercept_admin.update_rule(task_id, data.get("id", data.get("rule_id")), data)
            return jsonify({"rule": rule}), 200
        if action == "toggle":
            rule = intercept_admin.toggle_rule(
                task_id, data.get("id", data.get("rule_id")), bool(data.get("enabled", True))
            )
            return jsonify({"rule": rule}), 200
        if action == "judge":
            result = intercept_admin.set_judge_config(data, task_id)
            return jsonify({"judge": result.get("judge", {})}), 200
        if any(
            key in data
            for key in (
                "name",
                "match_target",
                "match_type",
                "message",
                "expires_at",
                "enabled",
                "timeout_enabled",
                "timeout_seconds",
                "timeout_action",
            )
        ):
            payload = dict(data)
            payload.setdefault("action", str(data.get("verdict", data.get("action_name", "ask")) or "ask"))
            rule = intercept_admin.create_rule(payload, task_id)
            return jsonify({"rule": rule}), 201
        rule = guard.add_rule(
            str(data.get("pattern", "") or ""),
            str(data.get("verdict", data.get("action_name", "ask")) or "ask"),
            str(data.get("reason", "") or ""),
            int(data.get("priority", 0) or 0),
            kind=str(data.get("kind", "regex") or "regex"),
        )
        return jsonify({"rule": rule}), 201
    except (ValueError, re.error) as exc:
        _log.warning("intercept rule rejected: %s: %s", type(exc).__name__, exc)
        return jsonify({"error": "invalid rule"}), 400


@loop_console_bp.route("/api/loop/intercept/decide", methods=["POST"])
@csrf_guard
def api_intercept_decide():
    """Approve or deny one pending intercept ask.

    Body: ``{"task", "item_id", "verdict": "approved|denied"}``.
    """
    from modules.lazy_loop import InterceptQueue

    data = _body()
    task_id = str(data.get("task", "") or "").strip()
    try:
        item_id = int(data.get("item_id", 0) or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "item_id must be an integer"}), 400
    verdict = str(data.get("verdict", "") or "").strip().lower()
    if verdict in ("approve", "allow"):
        verdict = "approved"
    if verdict in ("deny", "block"):
        verdict = "denied"
    if verdict not in ("approved", "denied"):
        return jsonify({"error": "verdict must be approved or denied"}), 400
    try:
        ok = InterceptQueue(task_id).decide(item_id, verdict)
    except Exception as exc:
        _log.warning("decide failed: %s", exc)
        return jsonify({"error": "decide failed"}), 500
    if not ok:
        return jsonify({"error": "unknown or already decided"}), 404
    return jsonify({"item_id": item_id, "verdict": verdict}), 200


# --------------------------------------------------------------------------
# LLM pool / catalogue
# --------------------------------------------------------------------------


def _llm_health() -> dict:
    """Read the persisted LLM breaker state without touching the pool."""
    import json
    import os

    path = Path(os.environ.get("LAZYOWN_LLM_HEALTH_PATH", "") or "sessions/lazy/llm_health.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"failures": {}, "last_failure": {}, "hard_trip": {}, "tpd_trip": {}}


@loop_console_bp.route("/api/loop/llm/health", methods=["GET"])
def api_llm_health():
    """Return LLM breaker state and the configured pool members."""
    members = []
    try:
        from modules.lazy_loop import LlmPool

        members = [
            {"member_id": m.member_id, "name": m.name, "model": m.model, "rank": m.rank} for m in LlmPool().members
        ]
    except Exception:
        members = []
    return jsonify({"health": _llm_health(), "members": members}), 200


@loop_console_bp.route("/api/loop/llm/retry", methods=["POST"])
@csrf_guard
def api_llm_retry():
    """Reset one member's breaker (or every member). Body: ``{"member_id"}``."""
    from modules.llm_pool import shared_registry

    member_id = str(_body().get("member_id", "") or "").strip()
    cleared = shared_registry().reset(member_id)
    return jsonify({"cleared": cleared, "member_id": member_id}), 200


def _llm_profile_payload() -> dict[str, Any]:
    """Return resolved local-model profile, runtime metrics and scheduler."""
    from modules.llm_timeouts import timeout_summary
    from modules.local_llm_profile import public as local_public
    from modules.loop import llm_metrics, llm_scheduler

    try:
        days = max(1, int(request.args.get("days", "30") or 30))
    except (TypeError, ValueError):
        days = 30
    return {
        "profile": local_public(),
        "metrics": llm_metrics.summary(days=days, task_id=str(request.args.get("task", "") or "")),
        "scheduler": llm_scheduler.summary(),
        "timeouts": timeout_summary(),
    }


@loop_console_bp.route("/api/loop/llm/records", methods=["GET"])
def api_llm_records():
    """Return filtered raw LLM exchange records and the recording switch."""
    from modules.lazy_loop import LlmPool

    pool = LlmPool()
    try:
        limit = max(1, min(500, int(request.args.get("limit", "100") or 100)))
    except (TypeError, ValueError):
        limit = 100
    records = pool.raw_records(
        limit,
        task_id=str(request.args.get("task", "") or ""),
        model=str(request.args.get("model", "") or ""),
        member=str(request.args.get("member", "") or ""),
        query=str(request.args.get("q", "") or ""),
    )
    return jsonify({"records": records, "recording": pool.record_raw(), "count": len(records)}), 200


@loop_console_bp.route("/api/loop/llm/records/settings", methods=["POST"])
@csrf_guard
def api_llm_records_settings():
    """Enable or disable raw LLM request/response recording."""
    from modules.lazy_loop import LlmPool

    pool = LlmPool()
    enabled = bool(_body().get("record_raw", False))
    return jsonify({"recording": pool.set_record_raw(enabled)}), 200


@loop_console_bp.route("/api/loop/llm/records/delete", methods=["POST"])
@csrf_guard
def api_llm_records_delete():
    """Delete raw LLM records for one task or the whole ledger."""
    from modules.lazy_loop import LlmPool

    task_id = str(_body().get("task", "") or "").strip()
    deleted = LlmPool().delete_raw_records(task_id)
    return jsonify({"deleted": deleted, "task": task_id}), 200


@loop_console_bp.route("/api/loop/llm/profile", methods=["GET"])
def api_llm_profile():
    """Return the local-Qwen runtime profile, metrics and scheduler state."""
    return jsonify(_llm_profile_payload()), 200


@loop_console_bp.route("/api/loop/llm/profile", methods=["POST"])
@csrf_guard
def api_llm_profile_set():
    """Validate and persist editable local-model profile keys."""
    from modules.local_llm_profile import save_patch

    body = _body()
    patch = body.get("profile") if isinstance(body.get("profile"), dict) else body
    try:
        save_patch(patch)
    except (KeyError, ValueError) as exc:
        return jsonify({"error": "invalid llm profile"}), 400
    except Exception as exc:
        _log.warning("local LLM profile write failed: %s", exc)
        return jsonify({"error": "local LLM profile write failed"}), 500
    return jsonify(_llm_profile_payload()), 200


@loop_console_bp.route("/api/llm/context/summary", methods=["GET"])
def api_llm_context_summary():
    """Return size-only LLM context telemetry grouped by lane and model."""
    from modules.loop import context_telemetry

    try:
        days = max(1, int(request.args.get("days", "30")))
    except ValueError:
        days = 30
    return jsonify(context_telemetry.summary(days=days, task_id=str(request.args.get("task", "") or ""))), 200


@loop_console_bp.route("/api/tasks/<task_id>/turbo", methods=["GET"])
def api_task_turbo_get(task_id: str):
    """Return the per-task turbo approval switch."""
    record = _engine().store.get(str(task_id)) or {}
    return jsonify({"task": str(task_id), "turbo": bool(record.get("turbo"))}), 200


@loop_console_bp.route("/api/tasks/<task_id>/turbo", methods=["POST"])
@csrf_guard
def api_task_turbo_set(task_id: str):
    """Set the per-task turbo approval switch. Body: ``{"enabled": bool}``."""
    enabled = bool(_body().get("enabled", False))
    ok = _engine().store.set_turbo(str(task_id), enabled)
    if not ok:
        return jsonify({"error": "unknown task"}), 404
    return jsonify({"task": str(task_id), "turbo": enabled}), 200


@loop_console_bp.route("/api/tasks/<task_id>/brief", methods=["GET"])
def api_task_brief(task_id: str):
    """Return the live coordination snapshot of one task."""
    from modules.lazy_engine import ExplorationGraph
    from modules.loop import task_brief

    engine = _engine()
    graph = ExplorationGraph(str(task_id))
    brief = task_brief.build(str(task_id), graph, engine.assets, engine.store)
    return jsonify({"task": str(task_id), "brief": brief, "rendered": task_brief.render(brief)}), 200


@loop_console_bp.route("/api/tasks/<task_id>/hypotheses", methods=["GET"])
def api_task_hypotheses(task_id: str):
    """Return open and closed hypotheses of one task."""
    from modules.lazy_engine import ExplorationGraph
    from modules.loop import hypotheses

    open_rows, closed_rows = hypotheses.overview(ExplorationGraph(str(task_id)))
    return jsonify({"open": open_rows, "closed": closed_rows}), 200


@loop_console_bp.route("/api/tasks/<task_id>/capabilities", methods=["GET"])
def api_task_capabilities(task_id: str):
    """Return the exploitation capability ledger of one task."""
    from modules.lazy_engine import ExplorationGraph
    from modules.loop import capabilities

    graph = ExplorationGraph(str(task_id))
    return jsonify({"capabilities": capabilities.overview(graph), "rendered": capabilities.render_block(graph)}), 200


@loop_console_bp.route("/api/tasks/<task_id>/frontier", methods=["GET"])
def api_task_coverage_frontier(task_id: str):
    """Return the ranked coverage frontier of one task."""
    from modules.lazy_engine import ExplorationGraph
    from modules.loop import coverage_frontier

    engine = _engine()
    graph = ExplorationGraph(str(task_id))
    try:
        top_n = max(1, int(request.args.get("top", str(coverage_frontier.DEFAULT_TOP_N))))
    except ValueError:
        top_n = coverage_frontier.DEFAULT_TOP_N
    return jsonify(
        {
            "enabled": coverage_frontier.enabled(str(task_id), engine.store),
            "total": coverage_frontier.open_count(str(task_id), graph, engine.assets, engine.store),
            "rows": coverage_frontier.rows(str(task_id), graph, engine.assets, engine.store, top_n=top_n),
        }
    ), 200


def _dreamer_context(task_id: str):
    """Return ``(engine, graph, activity)`` for one Dreamer request."""
    from modules.lazy_engine import ActivityLog, ExplorationGraph

    engine = _engine()
    return engine, ExplorationGraph(str(task_id)), ActivityLog(str(task_id))


@loop_console_bp.route("/api/tasks/<task_id>/dreamer", methods=["GET"])
def api_task_dreamer(task_id: str):
    """Return Dreamer batches for one task."""
    from modules.loop import dreamer

    status = str(request.args.get("status", "") or "")
    return jsonify({"task": str(task_id), "batches": dreamer.list_batches(str(task_id), status)}), 200


@loop_console_bp.route("/api/tasks/<task_id>/dreamer/run", methods=["POST"])
@csrf_guard
def api_task_dreamer_run(task_id: str):
    """Run one Dreamer pass and return its result."""
    from modules.loop import dreamer

    engine, graph, activity = _dreamer_context(task_id)
    force = bool(_body().get("force", False))
    return jsonify(dreamer.reflect(str(task_id), graph, activity, force=force, store=engine.store)), 200


@loop_console_bp.route("/api/tasks/<task_id>/dreamer/approve", methods=["POST"])
@csrf_guard
def api_task_dreamer_approve(task_id: str):
    """Approve one Dreamer batch. Body: ``{"batch", "candidates"}``."""
    from modules.loop import dreamer

    data = _body()
    _engine_row, graph, activity = _dreamer_context(task_id)
    candidates = data.get("candidates") or []
    return jsonify(
        dreamer.approve(
            str(task_id),
            str(data.get("batch", "")),
            graph,
            activity,
            [int(item) for item in candidates if str(item).isdigit()],
        )
    ), 200


@loop_console_bp.route("/api/tasks/<task_id>/dreamer/reject", methods=["POST"])
@csrf_guard
def api_task_dreamer_reject(task_id: str):
    """Reject one Dreamer batch. Body: ``{"batch"}``."""
    from modules.loop import dreamer

    return jsonify(dreamer.reject(str(task_id), str(_body().get("batch", "")))), 200


@loop_console_bp.route("/api/loop/triggers", methods=["POST"])
@csrf_guard
def api_loop_triggers_set():
    """Create or delete a task trigger.

    Body: ``{"action": "add|remove", "task", "kind", "value", "agent", "message"}``.
    """
    from modules.loop_triggers import TriggerStore

    data = _body()
    task_id = str(data.get("task", "") or "").strip()
    store = TriggerStore(task_id)
    if str(data.get("action", "add")) == "remove":
        try:
            ok = store.remove(int(data.get("trigger_id", 0) or 0))
        except Exception:
            ok = False
        return jsonify({"removed": bool(ok)}), 200
    try:
        item = store.add(
            str(data.get("kind", "interval") or "interval"),
            arg=str(data.get("arg", data.get("value", "")) or ""),
            every_sec=float(data.get("every_sec", data.get("value", 0)) or 0),
            agent=str(data.get("agent", "") or ""),
            message=str(data.get("message", "") or ""),
        )
    except Exception:
        return jsonify({"error": "trigger add failed"}), 400
    return jsonify({"trigger": item}), 201


def _enabled_verb_rows(limit: int = 300) -> list[dict[str, Any]]:
    """Return enabled shell verbs and addon triggers for the Flask catalogue.

    Args:
        limit: Maximum rows returned.

    Returns:
        List of compact verb rows; empty when the catalog is unavailable.
    """
    try:
        from modules import verb_catalog

        rows: list[dict[str, Any]] = []
        for name, entry in sorted(verb_catalog.entries().items()):
            if not entry.get("enabled"):
                continue
            rows.append(
                {
                    "name": name,
                    "phase": str(entry.get("phase", "") or ""),
                    "source": str(entry.get("source", "") or ""),
                    "risk": str(entry.get("risk", "") or ""),
                    "description": str(entry.get("description", "") or "")[:160],
                }
            )
            if len(rows) >= max(1, int(limit or 300)):
                break
        return rows
    except Exception:
        return []


@loop_console_bp.route("/api/loop/catalog", methods=["GET"])
def api_catalog():
    """Return tool bindings, lane names and the command catalogue size."""
    from modules.loop.stores import ToolCatalog

    bindings = ToolCatalog().bindings()
    commands = 0
    try:
        import json

        index = Path("cli/command_index.json")
        commands = len(json.loads(index.read_text(encoding="utf-8")))
    except Exception:
        commands = 0
    from modules.loop import action_spec

    return (
        jsonify(
            {
                "bindings": bindings,
                "agents": ["goals", "planner", "worker", "mainagent", "reporter", "retester"],
                "commands": commands,
                "actions": action_spec.catalogue(),
                "verbs": _enabled_verb_rows(),
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/catalog", methods=["POST"])
@csrf_guard
def api_catalog_bind():
    """Bind or unbind one tool to an agent lane.

    Body: ``{"action": "bind|unbind", "agent", "tool"}``.
    """
    from modules.loop.stores import ToolCatalog

    data = _body()
    agent = str(data.get("agent", "") or "").strip()
    tool = str(data.get("tool", "") or "").strip()
    if not agent or not tool:
        return jsonify({"error": "agent and tool are required"}), 400
    store = ToolCatalog()
    if str(data.get("action", "bind")) == "unbind":
        return jsonify({"tools": store.unbind(agent, tool)}), 200
    return jsonify({"tools": store.bind(agent, tool)}), 200


# --------------------------------------------------------------------------
# Campaign events, cron and compact world model
# --------------------------------------------------------------------------


@loop_console_bp.route("/loop/events", methods=["GET"])
def loop_events_page():
    """Render the campaign events console (catalog, recent events, triggers)."""
    return render_template("loop_events.html")


@loop_console_bp.route("/loop/cron", methods=["GET"])
def loop_cron_page():
    """Render the persistent campaign cron console."""
    return render_template("loop_cron.html")


@loop_console_bp.route("/loop/world", methods=["GET"])
def loop_world_page():
    """Render the compact full world-model console."""
    return render_template("loop_world.html")


@loop_console_bp.route("/api/loop/events", methods=["GET"])
def api_loop_events():
    """Return the event catalog, recent SQLite engine events and event triggers."""
    from modules import campaign_events
    from modules.loop_triggers import TriggerStore

    limit = _int_query("limit", 50, 1, 200)
    kind = str(request.args.get("kind", "") or "").strip()
    catalog = campaign_events.list_events()
    events = campaign_events.recent_events(kind=kind, limit=limit)
    triggers = [item for item in TriggerStore("").list() if item.get("kind") == "event"]
    return jsonify({"catalog": catalog, "events": events, "triggers": triggers}), 200


@loop_console_bp.route("/api/loop/events/toggle", methods=["POST"])
@csrf_guard
def api_loop_events_toggle():
    """Enable or disable one campaign event catalog entry.

    Body: ``{"id": "gym.metasploitable_full_chain.chain_failed", "enabled": true}``.
    """
    from modules import campaign_events

    data = _body()
    event_id = str(data.get("id", "") or "").strip()
    if not event_id:
        return jsonify({"error": "id is required"}), 400
    if campaign_events.get_event(event_id) is None:
        return jsonify({"error": "unknown event id"}), 404
    enabled = bool(data.get("enabled", True))
    changed = campaign_events.set_enabled(event_id, enabled)
    return jsonify({"id": event_id, "enabled": enabled, "changed": changed}), 200


@loop_console_bp.route("/api/loop/events/seed", methods=["POST"])
@csrf_guard
def api_loop_events_seed():
    """Re-seed the campaign event catalog and event triggers from YAML."""
    from modules import campaign_events

    return jsonify(campaign_events.seed_store()), 200


@loop_console_bp.route("/api/loop/cron", methods=["GET"])
def api_loop_cron():
    """Return cron scheduler status, jobs and recent runs."""
    from modules import campaign_cron

    limit = _int_query("limit", 30, 1, 200)
    return (
        jsonify(
            {
                "scheduler": campaign_cron.scheduler_status(),
                "jobs": campaign_cron.list_jobs(),
                "runs": campaign_cron.recent_runs(limit=limit),
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/cron/add", methods=["POST"])
@csrf_guard
def api_loop_cron_add():
    """Create or update one persistent campaign cron job.

    Body: ``{name, schedule, kind, misfire, enabled, payload}`` or the
    kind-specific fields (``command`` / ``chain``+``target`` / ``goal``).
    """
    from modules import campaign_cron

    data = _body()
    name = str(data.get("name", "") or "").strip()
    schedule = str(data.get("schedule", "") or "").strip()
    kind = str(data.get("kind", "command") or "command").strip().lower()
    payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
    if not payload:
        if kind == "command":
            payload = {"command": str(data.get("command", "") or "")}
        elif kind == "chain":
            payload = {
                "chain": str(data.get("chain", "") or ""),
                "target": str(data.get("target", "") or ""),
                "vars": data.get("vars") if isinstance(data.get("vars"), dict) else {},
            }
        elif kind == "task":
            payload = {
                "goal": str(data.get("goal", "") or ""),
                "description": str(data.get("description", "") or ""),
            }
    try:
        job = campaign_cron.add_job(
            name,
            schedule,
            kind=kind,
            payload=payload,
            enabled=bool(data.get("enabled", True)),
            misfire=str(data.get("misfire", "skip") or "skip"),
            created_by="c2",
        )
    except ValueError as exc:
        detail = str(exc)
        return jsonify({"error": detail}), 400
    return jsonify({"job": job}), 200


@loop_console_bp.route("/api/loop/cron/toggle", methods=["POST"])
@csrf_guard
def api_loop_cron_toggle():
    """Enable or disable one cron job. Body: ``{"name", "enabled"}``."""
    from modules import campaign_cron

    data = _body()
    name = str(data.get("name", "") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    if campaign_cron.get_job(name) is None:
        return jsonify({"error": "unknown cron job"}), 404
    enabled = bool(data.get("enabled", True))
    changed = campaign_cron.set_enabled(name, enabled)
    return jsonify({"name": name, "enabled": enabled, "changed": changed}), 200


@loop_console_bp.route("/api/loop/cron/remove", methods=["POST"])
@csrf_guard
def api_loop_cron_remove():
    """Delete one cron job. Body: ``{"name"}``."""
    from modules import campaign_cron

    name = str(_body().get("name", "") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    if campaign_cron.get_job(name) is None:
        return jsonify({"error": "unknown cron job"}), 404
    removed = campaign_cron.remove_job(name)
    return jsonify({"name": name, "removed": removed}), 200


@loop_console_bp.route("/api/loop/cron/run", methods=["POST"])
@csrf_guard
def api_loop_cron_run():
    """Run one cron job now in the background. Body: ``{"name"}``."""
    import threading

    from modules import campaign_cron

    name = str(_body().get("name", "") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    if campaign_cron.get_job(name) is None:
        return jsonify({"error": "unknown cron job"}), 404
    threading.Thread(
        target=campaign_cron.run_job,
        args=(name,),
        daemon=True,
        name=f"cron-run-{name[:24]}",
    ).start()
    return jsonify({"queued": True, "name": name}), 202


@loop_console_bp.route("/api/loop/cron/scheduler", methods=["POST"])
@csrf_guard
def api_loop_cron_scheduler():
    """Start or stop the in-process ticker. Body: ``{"action": "start|stop"}``."""
    from modules import campaign_cron

    action = str(_body().get("action", "") or "").strip().lower()
    if action == "start":
        campaign_cron.start_scheduler()
    elif action == "stop":
        campaign_cron.stop_scheduler()
    else:
        return jsonify({"error": "action must be start or stop"}), 400
    return jsonify(campaign_cron.scheduler_status()), 200


@loop_console_bp.route("/api/loop/world", methods=["GET"])
def api_loop_world():
    """Return the compact full world-model view and section counters."""
    from modules import world_model_compact

    target = str(request.args.get("target", "") or "").strip()
    budget = _int_query("budget", world_model_compact.DEFAULT_FULL_CHARS, 200, world_model_compact.MAX_FULL_CHARS)
    state = world_model_compact.load_state()
    sections = world_model_compact.build_sections(state, target=target)
    compact = world_model_compact.render_compact(state, target=target, budget=budget)
    return (
        jsonify(
            {
                "header": world_model_compact.header_line(state, target),
                "counts": {name: len(lines) for name, lines in sections},
                "compact": compact,
                "budget": budget,
                "artifacts": len(world_model_compact.session_artifacts()),
            }
        ),
        200,
    )


@loop_console_bp.route("/api/loop/world/query", methods=["GET"])
def api_loop_world_query():
    """Search the campaign stores through the read-only LLM navigation tool."""
    from modules.loop import campaign_query

    query_text = str(request.args.get("q", "") or "").strip()
    source = str(request.args.get("source", "all") or "all").strip().lower()
    target = str(request.args.get("target", "") or "").strip()
    limit = _int_query("limit", 10, 1, 40)
    text = campaign_query.query(query_text, source=source, target=target, limit=limit)
    return jsonify({"source": source, "text": text}), 200


@loop_console_bp.route("/api/loop/campaign/list", methods=["GET"])
def api_loop_campaign_list():
    """List known campaign manifests for the operator console."""
    from modules.loop import campaign_consolidator

    return jsonify({"campaigns": campaign_consolidator.list_campaigns(limit=_int_query("limit", 50, 1, 200))}), 200


@loop_console_bp.route("/api/loop/campaign/consolidated", methods=["GET"])
def api_loop_campaign_consolidated():
    """Return one consolidated campaign view for operators and LLM prompts."""
    from modules.loop import campaign_consolidator

    campaign_id = str(request.args.get("campaign_id", "") or request.args.get("campaign", "") or "").strip()
    task_id = _task()
    max_chars = _int_query("max_chars", 1200, 120, 8000)
    try:
        payload = campaign_consolidator.consolidate(
            campaign_id,
            task_id,
            max_commands=_int_query("commands", 30, 1, 200),
            max_errors=_int_query("errors", 12, 1, 100),
            max_findings=_int_query("findings", 30, 1, 200),
            max_chars=max_chars,
        )
    except ValueError:
        _log.info("campaign consolidation rejected invalid identifiers")
        return jsonify({"error": "invalid campaign or task identifier"}), 400
    except Exception as exc:
        _log.warning("campaign consolidation unavailable: %s", exc)
        return jsonify({"error": "campaign consolidation unavailable"}), 500
    if campaign_id and not payload.get("found"):
        return jsonify({"error": "unknown campaign"}), 404
    if _bool_query("ml"):
        try:
            payload["ml"] = campaign_consolidator.ml_report(
                campaign_id, task_id, history=_int_query("history", 12, 1, 50), max_chars=max_chars
            )
        except Exception:
            payload["ml"] = {}
    return jsonify(payload), 200


@loop_console_bp.route("/api/loop/campaign/ml", methods=["GET"])
def api_loop_campaign_ml():
    """Return campaign ML comparisons, regressions, projections and models."""
    from modules.loop import campaign_consolidator

    campaign_id = str(request.args.get("campaign_id", "") or request.args.get("campaign", "") or "").strip()
    task_id = _task()
    try:
        payload = campaign_consolidator.ml_report(
            campaign_id,
            task_id,
            history=_int_query("history", 12, 1, 50),
            max_chars=_int_query("max_chars", 1200, 120, 8000),
        )
    except ValueError:
        _log.info("campaign ML rejected invalid identifiers")
        return jsonify({"error": "invalid campaign or task identifier"}), 400
    except Exception as exc:
        _log.warning("campaign ML unavailable: %s", exc)
        return jsonify({"error": "campaign ML unavailable"}), 500
    if campaign_id and not payload.get("found"):
        return jsonify({"error": "unknown campaign"}), 404
    return jsonify(payload), 200


__all__ = ["loop_console_bp"]
