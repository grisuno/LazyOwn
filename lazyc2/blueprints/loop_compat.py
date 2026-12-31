"""Legacy and upstream compatibility API surfaces for the loop console.

Exposes the `/api/settings`, `/api/update`, `/api/logs`, `/api/traffic`,
`/api/exploration`, `/api/skills`, `/api/chat`, `/api/mcp` and `/api/notify`
shapes backed by the existing LazyOwn modules. Every handler validates input
and delegates to one module; no route owns policy or storage logic.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, jsonify, request, stream_with_context

from lazyc2.blueprints.loop_security import permission_denied_response
from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.security.csrf_flow import csrf_guard
from lazyc2.security.route_permissions import permission_for_endpoint

loop_compat_bp = Blueprint("loop_compat", __name__)
_log = logging.getLogger("lazyc2.loop_compat")
require_operator_session(loop_compat_bp)


@loop_compat_bp.before_request
def _enforce_route_permission():
    """Fail closed when a route has no RBAC permission decision."""
    permission = permission_for_endpoint(request.endpoint, request.method)
    if permission is None:
        return jsonify({"error": "permission policy missing"}), 403
    return permission_denied_response(permission)


def _body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _int_arg(name: str, default: int, low: int = 0, high: int = 100000) -> int:
    try:
        value = int(request.args.get(name, default) or default)
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _bool_arg(name: str, default: bool = False) -> bool:
    raw = request.args.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _error(exc: Exception):
    detail = str(exc).strip("'") or "not found"
    if isinstance(exc, KeyError):
        return jsonify({"error": detail}), 404
    if isinstance(exc, PermissionError):
        detail = str(exc)
        return jsonify({"error": detail}), 403
    if isinstance(exc, (ValueError, json.JSONDecodeError)):
        detail = str(exc) or "invalid request"
        return jsonify({"error": detail}), 400
    detail = f"{type(exc).__name__}: {str(exc)[:200]}"
    return jsonify({"error": detail}), 500


def _tasks() -> Any:
    from modules import lazy_loop

    return lazy_loop.TaskStore()


def _require_task(task_id: str) -> dict[str, Any]:
    record = _tasks().get(str(task_id or ""))
    if record is None:
        raise KeyError(f"unknown task: {task_id}")
    return record


def _active_file():
    from modules.loop import paths

    return paths.store_path("active_task.json")


def _active_task() -> str:
    from modules.loop.paths import load_json

    stored = load_json(_active_file(), {}).get("task_id") if _active_file().exists() else ""
    if stored and _tasks().get(str(stored)) is not None:
        return str(stored)
    rows = _tasks().list()
    if not rows:
        raise KeyError("no active task")
    return str(rows[0].get("task_id", "") or "")


def _resolve_task(query_name: str = "task") -> str:
    requested = str(request.args.get(query_name) or request.args.get("task_id") or _body().get("task") or "").strip()
    task_id = requested or _active_task()
    _require_task(task_id)
    return task_id


def _task_markdown(task_id: str) -> str:
    from modules import lazy_loop

    record = _require_task(task_id)
    graph = lazy_loop.ExplorationGraph(task_id)
    findings = graph.list("finding")
    lines = [
        f"# {record.get('name') or record.get('goal') or task_id}",
        "",
        f"- Task: `{task_id}`",
        f"- Goal: {record.get('goal', '')}",
        f"- Status: {record.get('status', '')}",
        f"- Findings: {len(findings)}",
        "",
        "## Findings",
        "",
    ]
    if not findings:
        lines.append("No findings recorded.")
    for node in findings:
        meta = dict(node.meta or {})
        lines.extend(
            [
                f"### {meta.get('name') or node.text}",
                "",
                f"- Severity: {meta.get('severity', 'unknown')}",
                f"- Status: {meta.get('status', '')}",
                f"- Description: {node.text}",
                "",
                str(meta.get("summary") or meta.get("poc") or node.text or ""),
                "",
            ]
        )
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Stats / logs / update / active / report / audit / gc
# --------------------------------------------------------------------------


@loop_compat_bp.route("/api/stats", methods=["GET"])
def api_stats():
    """Return dashboard counters from loop stores and asset graph."""
    from modules import lazy_loop

    out: dict[str, Any] = {"engine_mode": "idle", "llm_configured": False}
    try:
        rows = _tasks().list()
        out["tasks"] = len(rows)
        active = [r for r in rows if str(r.get("status", "")) in {"running", "queued"}]
        out["engine_mode"] = "running" if active else "idle"
    except Exception:
        out["tasks"] = 0
    try:
        counts: dict[str, int] = {}
        total = 0
        for node in lazy_loop.AssetGraph().list():
            counts[node.kind] = counts.get(node.kind, 0) + 1
            total += 1
        out["assets"] = counts
        out["asset_total"] = total
    except Exception:
        out["assets"] = {}
    try:
        out["traffic"] = len(_all_traffic(limit=2000))
    except Exception:
        out["traffic"] = 0
    try:
        pool = lazy_loop.LlmPool()
        out["llm_configured"] = bool(getattr(pool, "members", []))
    except Exception as exc:
        _log.debug("stats llm probe failed: %s", exc)
    return jsonify(out), 200


def _log_line(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "seq": int(row.get("seq", 0) or 0),
        "id": int(row.get("seq", 0) or 0),
        "ts": datetime.fromtimestamp(float(row.get("ts", 0.0) or 0.0), tz=UTC).isoformat(),
        "level": str(row.get("level", "INFO")),
        "tag": str(row.get("logger", "")),
        "text": str(row.get("message", "")),
    }


@loop_compat_bp.route("/api/logs", methods=["GET"])
def api_logs():
    """Return recent redacted log lines newer than the seq cursor."""
    from modules.loop import log_tail

    log_tail.install()
    since = _int_arg("since", 0, 0, 10**9)
    limit = _int_arg("limit", 500, 1, 2000)
    data = log_tail.history(limit=2000, cursor=since)
    items = [_log_line(row) for row in data.get("items", [])]
    cursor = int(data.get("last_seq", 0) or since)
    return jsonify({"items": items[-limit:], "cursor": cursor}), 200


@loop_compat_bp.route("/api/logs/history", methods=["GET"])
def api_logs_history():
    """Return redacted log history with a before-seq cursor."""
    from modules.loop import log_tail

    before = _int_arg("before", 0, 0, 10**9)
    limit = _int_arg("limit", 200, 1, 500)
    rows = [_log_line(row) for row in log_tail.history(limit=3000).get("items", [])]
    if before:
        rows = [row for row in rows if int(row.get("seq", 0) or 0) < before]
    shown = rows[-limit:]
    return jsonify({"items": shown, "has_more": len(rows) > len(shown)}), 200


@loop_compat_bp.route("/api/logs/stream", methods=["GET"])
def api_logs_stream():
    """Stream redacted log lines as SSE; replay first then optionally follow."""
    from modules.loop import log_tail

    log_tail.install()
    since = _int_arg("since", 0, 0, 10**9)
    follow = _bool_arg("follow", False)
    max_sec = float(request.args.get("max_sec", 30) or 30)

    def _events():
        cursor = since
        started = time.time()
        data = log_tail.history(limit=1000, cursor=cursor)
        for row in data.get("items", []):
            item = _log_line(row)
            cursor = max(cursor, int(item["seq"]))
            yield f"id: {item['seq']}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
        while follow and time.time() - started < max_sec:
            time.sleep(0.3)
            batch = log_tail.history(limit=1000, cursor=cursor).get("items", [])
            if not batch:
                yield ": ping\n\n"
                continue
            for row in batch:
                item = _log_line(row)
                cursor = max(cursor, int(item["seq"]))
                yield f"id: {item['seq']}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"

    return Response(
        stream_with_context(_events()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@loop_compat_bp.route("/api/update/check", methods=["GET"])
def api_update_check():
    """Check whether the working tree is behind origin using git self-update."""
    from modules import selfupdate

    branch = str(request.args.get("branch", "") or "")
    try:
        info = selfupdate.check(branch)
    except Exception as exc:
        info = {"ok": False, "error": str(exc)[:300]}
    try:
        dirty = selfupdate.dirty()
    except Exception:
        dirty = False
    out = {
        "ok": bool(info.get("ok")),
        "mode": "git",
        "current": str(info.get("head", "") or ""),
        "branch": str(info.get("branch", "") or branch or ""),
        "behind": int(info.get("behind", 0) or 0),
        "ahead": int(info.get("ahead", 0) or 0),
        "has_update": bool(info.get("ok") and int(info.get("behind", 0) or 0) > 0),
        "dirty": dirty,
        "error": str(info.get("error", "") or ""),
    }
    return jsonify(out), 200


@loop_compat_bp.route("/api/update/apply", methods=["POST"])
@csrf_guard
def api_update_apply():
    """Fast-forward the tree when clean; requires explicit confirm=true."""
    from modules import selfupdate

    data = _body()
    if not bool(data.get("confirm", data.get("yes", False))):
        return jsonify({"ok": False, "error": "confirmation required (confirm=true)"}), 400
    branch = str(data.get("branch", "") or request.args.get("branch", "") or "")
    try:
        result = selfupdate.apply(branch, confirm=True)
    except Exception as exc:
        return _error(exc)
    return jsonify({"ok": bool(result.get("applied")), "result": result}), (200 if result.get("applied") else 400)


@loop_compat_bp.route("/api/update/rollback", methods=["POST"])
@csrf_guard
def api_update_rollback():
    """Report that git self-update has no binary rollback slot."""
    return jsonify(
        {"ok": False, "error": "git self-update does not stage rollback binaries; use git checkout manually"}
    ), 400


@loop_compat_bp.route("/api/update/stream", methods=["GET"])
def api_update_stream():
    """Stream the current update state once, optionally polling."""
    state = {"phase": "idle", "percent": -1, "message": "no update in progress", "error": ""}
    return Response(
        f"data: {json.dumps(state)}\n\n",
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@loop_compat_bp.route("/api/settings", methods=["GET"])
def api_settings_get():
    """Return public runtime settings with secret presence flags only."""
    from modules.loop import settings

    return jsonify(settings.payload()), 200


@loop_compat_bp.route("/api/settings", methods=["PUT", "POST"])
@csrf_guard
def api_settings_set():
    """Validate and persist a settings patch."""
    from modules.loop import settings

    try:
        return jsonify(settings.save_patch(_body())), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/settings/web-search/test", methods=["POST"])
@csrf_guard
def api_settings_web_search_test():
    """Run one bounded web-search connectivity probe."""
    from modules.loop import settings

    data = _body()
    result = settings.test_web_search(
        backend=str(data.get("web_search_backend", "") or ""),
        proxy=str(data.get("web_search_proxy", "") or ""),
        brave_key=str(data.get("brave_search_api_key", "") or ""),
        tavily_key=str(data.get("tavily_search_api_key", "") or ""),
    )
    return jsonify(result), 200


@loop_compat_bp.route("/api/settings/python/detect", methods=["POST"])
@csrf_guard
def api_settings_python_detect():
    """Detect and store the available Python interpreter path."""
    from modules.loop import settings

    try:
        return jsonify({"python_interpreter": settings.detect_python()}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/active", methods=["POST"])
@csrf_guard
def api_active_task():
    """Set the active task used when legacy endpoints omit ?task."""
    from modules.loop.paths import save_json

    data = _body()
    task_id = str(data.get("task") or data.get("task_id") or request.args.get("task") or "").strip()
    try:
        record = _require_task(task_id)
    except Exception as exc:
        return _error(exc)
    save_json(_active_file(), {"task_id": task_id, "updated": time.time()})
    return jsonify({"task_id": task_id, "task": record}), 200


@loop_compat_bp.route("/api/report", methods=["GET"])
def api_report():
    """Return a Markdown report for the selected/active task."""
    try:
        task_id = _resolve_task()
        return Response(_task_markdown(task_id), mimetype="text/markdown; charset=utf-8")
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/audit", methods=["GET"])
def api_audit():
    """Return guard audit entries and attributions for one task."""
    try:
        task_id = _resolve_task()
        from modules.lazy_loop import Guard

        guard = Guard(task_id)
        entries = guard.audit(limit=_int_arg("limit", 200, 1, 1000))
        attributions = guard.attributions() if hasattr(guard, "attributions") else []
        return jsonify({"entries": entries, "attributions": attributions}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/gc", methods=["POST"])
@csrf_guard
def api_gc():
    """Return the upstream no-op garbage-collection shape."""
    return jsonify({"removed": 0}), 200


# --------------------------------------------------------------------------
# LLM / chat aliases
# --------------------------------------------------------------------------


@loop_compat_bp.route("/api/llm", methods=["GET"])
def api_llm_get():
    """Return active LLM profile/profiles."""
    from modules.loop import observability

    data = observability.llm_profiles()
    return jsonify(
        {"profile": data.get("active", {}), "profiles": data.get("profiles", []), "active": data.get("active", {})}
    ), 200


@loop_compat_bp.route("/api/llm", methods=["POST", "PUT"])
@csrf_guard
def api_llm_set():
    """Update the local LLM profile."""
    from modules.loop import observability

    try:
        data = observability.save_llm_profile(_body())
        return jsonify({"profile": data.get("active", {}), **data}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/llm/records", methods=["GET"])
def api_llm_records_list():
    """Return raw LLM records with the same filters as the loop console."""
    from modules.lazy_loop import LlmPool

    pool = LlmPool()
    records = pool.raw_records(
        _int_arg("limit", 100, 1, 500),
        task_id=str(request.args.get("task", "") or ""),
        model=str(request.args.get("model", "") or ""),
        member=str(request.args.get("member", "") or ""),
        query=str(request.args.get("q", "") or ""),
    )
    return jsonify({"records": records, "recording": pool.record_raw(), "count": len(records)}), 200


@loop_compat_bp.route("/api/llm/records", methods=["DELETE"])
@csrf_guard
def api_llm_records_delete_compat():
    """Delete raw LLM records for one task or all tasks."""
    from modules.lazy_loop import LlmPool

    task_id = str(request.args.get("task") or _body().get("task") or "").strip()
    deleted = LlmPool().delete_raw_records(task_id)
    return jsonify({"deleted": deleted, "task": task_id}), 200


@loop_compat_bp.route("/api/chat/mentions", methods=["GET"])
def api_chat_mentions():
    """Search chat @mention candidates."""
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


@loop_compat_bp.route("/api/chat/upload", methods=["POST"])
@csrf_guard
def api_chat_upload_alias():
    """Store chat attachments safely (legacy alias)."""
    from modules.loop import chat_uploads

    scope = str(request.form.get("scope") or request.args.get("scope") or "task").strip().lower()
    owner = str(request.form.get("id") or request.args.get("id") or request.form.get("task") or "").strip()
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


@loop_compat_bp.route("/api/chat", methods=["POST"])
@csrf_guard
def api_chat_send_alias():
    """Send a task chat message with optional hint/intent/goal steering."""
    data = _body()
    try:
        task_id = str(data.get("task") or request.args.get("task") or "").strip() or _active_task()
        _require_task(task_id)
        from modules.lazy_loop import LazyLoopEngine, TaskChat

        applied: list[str] = []
        engine = LazyLoopEngine()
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
        message = str(data.get("message", "") or "").strip()
        answer = ""
        if message:
            try:
                from modules import lazy_mentions

                message = lazy_mentions.compose_message(message)
            except Exception as exc:
                _log.debug("mention compose failed: %s", exc)
            result = TaskChat().say(task_id, message, pool=None, session=str(data.get("session", "main") or "main"))
            answer = str(result.get("answer", ""))
        if not message and not applied:
            answer = _task_markdown(task_id).splitlines()[0]
        return jsonify({"answer": answer, "applied": applied, "mode": "rule", "status": "accepted"}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/tasks/<task_id>/coverage", methods=["GET"])
def api_tasks_coverage(task_id: str):
    """Return task-scoped coverage counters."""
    try:
        _require_task(task_id)
        from modules import lazy_loop

        record = _require_task(task_id)
        graph = lazy_loop.ExplorationGraph(task_id)
        assets = lazy_loop.AssetGraph()
        coverage = assets.coverage_for(graph, record.get("scope", []))
        return jsonify({"enabled": True, **coverage}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/tasks/<task_id>/control", methods=["POST"])
@csrf_guard
def api_task_control(task_id: str):
    """Run one task control action (pause/resume/stop/delete)."""
    try:
        from modules.loop import task_admin

        data = _body()
        action = str(data.get("action") or "pause").strip().lower()
        if action == "delete":
            return jsonify(task_admin.delete_task(task_id)), 200
        result = task_admin.control_batch([task_id], action, str(data.get("reason") or ""))
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/task-archives", methods=["GET"])
def api_task_archives_list():
    """List task archive jobs."""
    from modules.loop import task_archive_package as archives

    try:
        data = archives.list_jobs()
        return jsonify(data if isinstance(data, dict) else {"jobs": data}), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Traffic compatibility
# --------------------------------------------------------------------------


def _task_ids_with_traffic() -> list[str]:
    ids = [""]
    try:
        for row in _tasks().list():
            tid = str(row.get("task_id", "") or "")
            if tid and tid not in ids:
                ids.append(tid)
    except Exception as exc:
        _log.debug("task ids scan failed: %s", exc)
    return ids


def _all_traffic(limit: int = 2000) -> list[dict[str, Any]]:
    from modules.lazy_loop import TrafficLog

    rows: list[dict[str, Any]] = []
    for task_id in _task_ids_with_traffic():
        try:
            for record in TrafficLog(task_id).read(limit):
                item = dict(record)
                item["task_id"] = task_id
                rows.append(item)
        except Exception:
            continue
    rows.sort(key=lambda row: -float(row.get("ts", 0.0) or 0.0))
    return rows[:limit]


def _exchange_host(record: dict[str, Any]) -> str:
    meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    for key in ("host", "target", "domain", "url", "endpoint"):
        value = str(meta.get(key, "") or "").strip()
        if value:
            if "://" in value:
                try:
                    from urllib.parse import urlsplit

                    return str(urlsplit(value).hostname or value)
                except Exception:
                    return value
            return value.split("/")[0]
    import re

    for source in (str(record.get("command", "") or ""), str(record.get("output", "") or "")):
        match = re.search(r"https?://([A-Za-z0-9._:-]+)", source)
        if match:
            return match.group(1).split("@")[-1].split(":")[0]
        match = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", source)
        if match:
            return match.group(0)
    return ""


def _exchange_row(record: dict[str, Any]) -> dict[str, Any]:
    meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    host = _exchange_host(record)
    command = str(record.get("command", "") or "")
    return {
        "id": str(record.get("digest", "") or ""),
        "digest": str(record.get("digest", "") or ""),
        "task_id": str(record.get("task_id", "") or ""),
        "ts": float(record.get("ts", 0.0) or 0.0),
        "host": host,
        "method": str(meta.get("method", meta.get("kind", record.get("kind", "bash"))) or "bash").upper(),
        "path": str(meta.get("path", "") or command[:200]),
        "query": str(meta.get("query", "") or ""),
        "status": str(meta.get("status", record.get("kind", "bash")) or ""),
        "kind": str(record.get("kind", "bash") or "bash"),
        "command": command[:2000],
        "preview": str(record.get("preview", "") or "")[:2000],
        "bytes": int(record.get("bytes", 0) or 0),
        "truncated": bool(record.get("truncated", False)),
        "meta": meta,
    }


@loop_compat_bp.route("/api/traffic", methods=["GET"])
def api_traffic_list():
    """Return paged command/proxy traffic with host/query/status filters."""
    page = _int_arg("page", 0, 0, 100000)
    size = _int_arg("size", 100, 1, 500)
    host = str(request.args.get("host", "") or "").strip().lower()
    method = str(request.args.get("method", "") or "").strip().upper()
    path_filter = str(request.args.get("path", "") or "").strip().lower()
    query = str(request.args.get("q", "") or "").strip().lower()
    status = str(request.args.get("status", "") or "").strip().lower()
    body_filter = str(request.args.get("body", "") or "").strip().lower()
    rows = [_exchange_row(record) for record in _all_traffic(limit=5000)]
    total_all = len(rows)
    if host:
        rows = [row for row in rows if host in row["host"].lower() or host in row["command"].lower()]
    if method:
        rows = [row for row in rows if row["method"] == method]
    if path_filter:
        rows = [row for row in rows if path_filter in row["path"].lower()]
    if status:
        rows = [row for row in rows if status in row["status"].lower()]
    if body_filter:
        rows = [row for row in rows if body_filter in row["preview"].lower()]
    if query:
        rows = [row for row in rows if query in (row["host"] + " " + row["command"] + " " + row["preview"]).lower()]
    matched = len(rows)
    start = page * size
    return (
        jsonify(
            {
                "enabled": True,
                "proxy": "",
                "count": total_all,
                "total": matched,
                "page": page,
                "size": size,
                "exchanges": rows[start : start + size],
            }
        ),
        200,
    )


@loop_compat_bp.route("/api/traffic/hosts", methods=["GET"])
def api_traffic_hosts():
    """Return distinct traffic hosts with counts."""
    counts: dict[str, int] = {}
    for row in _all_traffic(limit=5000):
        host = _exchange_host(row)
        if host:
            counts[host] = counts.get(host, 0) + 1
    hosts = [{"host": host, "count": count} for host, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return jsonify({"hosts": hosts}), 200


def _rewrite_traffic(remove_ids: set[tuple[str, str]]) -> int:
    from modules.lazy_loop import TrafficLog
    from modules.loop import paths

    removed = 0
    for task_id in _task_ids_with_traffic():
        log = TrafficLog(task_id)
        path = Path(log._path)
        if not path.exists():
            continue
        kept: list[str] = []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            digest = str(record.get("digest", "") or "")
            if (task_id, digest) in remove_ids:
                removed += 1
                continue
            kept.append(json.dumps(record, ensure_ascii=False))
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
            tmp.replace(path)
            paths.restrict_file(path)
        except OSError:
            continue
    return removed


@loop_compat_bp.route("/api/traffic", methods=["DELETE"])
@csrf_guard
def api_traffic_delete():
    """Delete traffic for a host substring (?host=) or exact hosts body."""
    host = str(request.args.get("host", "") or "").strip().lower()
    body_hosts = [str(item).strip().lower() for item in (_body().get("hosts") or []) if str(item).strip()]
    if not host and not body_hosts:
        return jsonify({"error": "missing host"}), 400
    remove: set[tuple[str, str]] = set()
    for record in _all_traffic(limit=10000):
        task_id = str(record.get("task_id", "") or "")
        record_host = _exchange_host(record).lower()
        haystack = " ".join(
            [record_host, str(record.get("command", "") or ""), str(record.get("output", "") or "")]
        ).lower()
        if body_hosts:
            if record_host and any(record_host == wanted for wanted in body_hosts):
                remove.add((task_id, str(record.get("digest", "") or "")))
        elif host and (host in record_host or host in haystack):
            remove.add((task_id, str(record.get("digest", "") or "")))
    if not remove:
        return jsonify({"deleted": 0}), 200
    deleted = _rewrite_traffic(remove)
    return jsonify({"deleted": deleted}), 200


@loop_compat_bp.route("/api/traffic/hosts", methods=["DELETE"])
@csrf_guard
def api_traffic_hosts_delete():
    """Delete exact hosts supplied as a JSON list."""
    hosts = [str(item).strip().lower() for item in (_body().get("hosts") or []) if str(item).strip()]
    if not hosts:
        return jsonify({"error": "missing hosts"}), 400
    remove: set[tuple[str, str]] = set()
    for record in _all_traffic(limit=10000):
        host = _exchange_host(record).lower()
        if host and host in hosts:
            remove.add((str(record.get("task_id", "") or ""), str(record.get("digest", "") or "")))
    return jsonify({"deleted": _rewrite_traffic(remove)}), 200


@loop_compat_bp.route("/api/traffic/all", methods=["DELETE"])
@csrf_guard
def api_traffic_delete_all():
    """Clear every traffic ledger stream."""
    from modules.lazy_loop import TrafficLog

    removed = 0
    for task_id in _task_ids_with_traffic():
        try:
            removed += TrafficLog(task_id).clear()
        except Exception:
            continue
    return jsonify({"deleted": removed, "reclaimed": 0}), 200


def _find_exchange(identifier: str, task_id: str = "") -> tuple[str, dict[str, Any]]:
    from modules.lazy_loop import TrafficLog

    candidates = [task_id] if task_id else _task_ids_with_traffic()
    for current in candidates:
        record = TrafficLog(current).get(str(identifier))
        if record:
            record["task_id"] = current
            return current, record
    raise KeyError(f"unknown traffic exchange: {identifier}")


@loop_compat_bp.route("/api/traffic/exchange", methods=["GET"])
def api_traffic_exchange():
    """Return one full raw exchange by digest."""
    identifier = str(request.args.get("id", "") or "").strip()
    if not identifier:
        return jsonify({"error": "missing id"}), 400
    try:
        task_id, record = _find_exchange(identifier, str(request.args.get("task", "") or ""))
        from modules.lazy_loop import TrafficLog

        wire = TrafficLog(task_id).wire(identifier) or str(record.get("output", "") or "")
        row = _exchange_row(record)
        return (
            jsonify(
                {
                    "req": {
                        "id": identifier,
                        "method": row["method"],
                        "url": row["path"],
                        "body": record.get("command", ""),
                        "headers": {},
                    },
                    "resp": {"status": row["status"], "body": wire[:200000], "preview": row["preview"], "headers": {}},
                    "exchange": row,
                    "task_id": task_id,
                    "wire": wire if len(wire) <= 200000 else wire[:200000],
                    "truncated": len(wire) > 200000,
                }
            ),
            200,
        )
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/traffic/blob", methods=["GET"])
def api_traffic_blob():
    """Download one oversized body by SHA-256 or traffic digest."""
    import hashlib

    digest = str(request.args.get("hash", "") or "").strip().lower()
    if not digest:
        return jsonify({"error": "missing hash"}), 400
    try:
        task_id, record = _find_exchange(digest, str(request.args.get("task", "") or ""))
        from modules.lazy_loop import TrafficLog

        data = TrafficLog(task_id).wire(digest) or str(record.get("output", "") or "")
        raw = data.encode("utf-8", errors="replace")
        return Response(
            raw,
            mimetype="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{hashlib.sha256(raw).hexdigest()[:16]}.bin"'},
        )
    except Exception as exc:
        _log.debug("traffic blob exchange lookup failed: %s", exc)
    if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
        from modules.loop import evidence_blobs

        try:
            chunk = evidence_blobs.read("", digest, offset=0, length=evidence_blobs.MAX_BLOB_BYTES)
            return Response(
                chunk.get("chunk", "").encode("utf-8", errors="replace"), mimetype="application/octet-stream"
            )
        except Exception as exc:
            return _error(exc)
    return jsonify({"error": "unknown blob"}), 404


# --------------------------------------------------------------------------
# Exploration compatibility
# --------------------------------------------------------------------------


def _node_row(node: Any) -> dict[str, Any]:
    return {
        "id": int(getattr(node, "node_id", 0) or 0),
        "node_id": int(getattr(node, "node_id", 0) or 0),
        "kind": str(getattr(node, "kind", "") or ""),
        "text": str(getattr(node, "text", "") or ""),
        "state": str(getattr(node, "state", "") or ""),
        "priority": int(getattr(node, "priority", 0) or 0),
        "meta": dict(getattr(node, "meta", {}) or {}),
        "created": float(getattr(node, "created", 0.0) or 0.0),
        "updated": float(getattr(node, "updated", 0.0) or 0.0),
    }


@loop_compat_bp.route("/api/exploration/frontier", methods=["GET"])
def api_exploration_frontier():
    """Return pending frontier intents for one task."""
    try:
        task_id = _resolve_task()
        from modules import lazy_loop

        graph = lazy_loop.ExplorationGraph(task_id)
        pending = lazy_loop.Frontier(graph).pending()
        return jsonify(
            {"task": task_id, "frontier": [_node_row(n) for n in pending], "items": [_node_row(n) for n in pending]}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/findings", methods=["GET"])
def api_exploration_findings():
    """Return global filtered findings with pagination."""
    from modules.loop import finding_workflow

    try:
        filters = {
            "task": request.args.get("task", ""),
            "task_id": request.args.get("task_id", ""),
            "severity": request.args.get("severity", ""),
            "status": request.args.get("status", ""),
            "vulnclass": request.args.get("vulnclass", ""),
            "q": request.args.get("q", ""),
            "asset_scope": request.args.get("asset_scope", ""),
        }
        page = _int_arg("page", 1, 1, 100000)
        limit = _int_arg("limit", 50, 1, 500)
        sort = str(request.args.get("sort", "") or "")
        rows = finding_workflow.filter_rows(filters, limit=limit, offset=(page - 1) * limit, sort=sort)
        total = finding_workflow.count_rows(filters)
        return jsonify({"findings": rows, "rows": rows, "total": total, "page": page, "page_size": limit}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/findings/<identifier>", methods=["GET"])
def api_exploration_finding_detail(identifier: str):
    """Return one finding by global id or task:node id."""
    from modules.loop import finding_workflow

    try:
        return jsonify(
            {"finding": finding_workflow.get_finding(identifier, str(request.args.get("task", "") or ""))}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/intents", methods=["GET"])
def api_exploration_intents():
    """Return intents for a task."""
    try:
        task_id = _resolve_task()
        from modules import lazy_loop

        rows = [_node_row(n) for n in lazy_loop.ExplorationGraph(task_id).list("intent")]
        return jsonify({"task": task_id, "intents": rows, "total": len(rows)}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/graph", methods=["GET"])
def api_exploration_graph():
    """Return the exploration graph for one task."""
    try:
        task_id = _resolve_task()
        from modules import lazy_loop

        engine = lazy_loop.LazyLoopEngine()
        return jsonify(engine.loop_graph(task_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/nodes", methods=["GET"])
def api_exploration_nodes():
    """Return task graph nodes, optionally filtered by kind/state."""
    try:
        task_id = _resolve_task()
        from modules import lazy_loop

        kind = str(request.args.get("kind", "") or "")
        state = str(request.args.get("state", "") or "")
        rows = [_node_row(n) for n in lazy_loop.ExplorationGraph(task_id).list(kind)]
        if state:
            rows = [row for row in rows if row["state"] == state]
        return jsonify({"task": task_id, "nodes": rows, "total": len(rows)}), 200
    except Exception as exc:
        return _error(exc)


def _activity_row(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(record.get("id", 0) or 0),
        "seq": int(record.get("id", 0) or 0),
        "ts": float(record.get("ts", 0.0) or 0.0),
        "task": str(record.get("task", "") or ""),
        "worker": str(record.get("worker", "") or ""),
        "kind": str(record.get("kind", "") or ""),
        "text": str(record.get("text", "") or ""),
        "summary": str(record.get("text", "") or "")[:500],
        "intent_id": int(record.get("intent_id", 0) or 0),
        "tool_use_id": str(record.get("tool_use_id", "") or ""),
        "data": record.get("data", {}),
    }


@loop_compat_bp.route("/api/exploration/activity", methods=["GET"])
def api_exploration_activity():
    """Return recent activity rows for a task."""
    try:
        task_id = _resolve_task()
        from modules import lazy_loop

        log = lazy_loop.ActivityLog(task_id)
        since = _int_arg("since", 0, 0, 10**9)
        limit = _int_arg("limit", 200, 1, 500)
        records = [_activity_row(row) for row in log.read(2000)]
        if since:
            records = [row for row in records if int(row["seq"]) > since]
        intent = _int_arg("intent", 0, 0, 10**9)
        if intent:
            records = [row for row in records if int(row["intent_id"]) == intent]
        shown = records[-limit:]
        cursor = max([int(row["seq"]) for row in shown], default=since)
        return jsonify({"task": task_id, "items": shown, "activity": shown, "cursor": cursor}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/activity/history", methods=["GET"])
def api_exploration_activity_history():
    """Return reverse-paginated activity history for one session."""
    try:
        task_id = _resolve_task()
        from modules import lazy_loop

        before = _int_arg("before", 0, 0, 10**9)
        limit = _int_arg("limit", 200, 1, 500)
        rows = [_activity_row(row) for row in lazy_loop.ActivityLog(task_id).read(5000)]
        snapshot = max([int(row["seq"]) for row in rows], default=0)
        if before:
            rows = [row for row in rows if int(row["seq"]) < before]
        session = str(request.args.get("session", "") or "")
        if session == "plan":
            rows = [row for row in rows if row["worker"] == "planner"]
        elif session.startswith("intent:"):
            wanted = session.split(":", 1)[1]
            rows = [row for row in rows if str(row["intent_id"]) == wanted]
        shown = rows[-limit:]
        earliest = int(shown[0]["seq"]) if shown else before
        return jsonify(
            {
                "items": shown,
                "snapshot_cursor": snapshot,
                "earliest_cursor": earliest,
                "has_more": len(rows) > len(shown),
            }
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/activity/stream", methods=["GET"])
def api_exploration_activity_stream():
    """Stream task activity as SSE; replays since cursor then follows optionally."""
    try:
        task_id = _resolve_task()
    except Exception as exc:
        return _error(exc)
    since = _int_arg("since", 0, 0, 10**9)
    follow = _bool_arg("follow", False)
    max_sec = float(request.args.get("max_sec", 30) or 30)

    def _events():
        from modules import lazy_loop

        log = lazy_loop.ActivityLog(task_id)
        cursor = since
        started = time.time()
        rows = [_activity_row(row) for row in log.read(5000) if int(row.get("id", 0) or 0) > cursor]
        for row in rows:
            cursor = max(cursor, row["seq"])
            yield f"id: {row['seq']}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
        while follow and time.time() - started < max_sec:
            time.sleep(0.3)
            fresh = [_activity_row(row) for row in log.read(5000) if int(row.get("id", 0) or 0) > cursor]
            if not fresh:
                yield ": ping\n\n"
                continue
            for row in fresh:
                cursor = max(cursor, row["seq"])
                yield f"id: {row['seq']}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"

    return Response(
        stream_with_context(_events()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@loop_compat_bp.route("/api/exploration/activity/<int:seq>", methods=["GET"])
def api_exploration_activity_detail(seq: int):
    """Return one activity record's detail payload."""
    try:
        task_id = _resolve_task()
        from modules import lazy_loop

        row = next(
            (item for item in lazy_loop.ActivityLog(task_id).read(5000) if int(item.get("id", 0) or 0) == int(seq)),
            None,
        )
        if row is None:
            raise KeyError(f"activity not found: {seq}")
        return jsonify({"detail": row.get("data") or row.get("text", ""), "activity": _activity_row(row)}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/main-sessions", methods=["GET"])
def api_exploration_main_sessions():
    """Return task main-chat sessions and current segment."""
    try:
        task_id = _resolve_task()
        from modules.lazy_loop import TaskChat

        chat = TaskChat()
        sessions = chat.conversations(task_id)
        named = [row for row in sessions if str(row.get("session", "")).startswith("main")]
        if not named:
            chat.update_conversation(task_id, "main", title="Main")
            sessions = chat.conversations(task_id)
            named = [row for row in sessions if str(row.get("session", "")).startswith("main")]
        current = max(
            [int(str(row["session"]).split("-")[-1]) for row in named if str(row["session"]).split("-")[-1].isdigit()],
            default=0,
        )
        return jsonify({"sessions": named, "current": current, "task": task_id}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/main-session/new", methods=["POST"])
@csrf_guard
def api_exploration_main_session_new():
    """Create a fresh main-chat session segment."""
    try:
        task_id = _resolve_task()
        from modules.lazy_loop import TaskChat

        chat = TaskChat()
        existing = [str(row.get("session", "")) for row in chat.conversations(task_id)]
        numbers: list[int] = []
        for name in existing:
            if name == "main":
                numbers.append(0)
            elif name.startswith("main-") and name.split("-")[-1].isdigit():
                numbers.append(int(name.split("-")[-1]))
        seq = (max(numbers) + 1) if numbers else 0
        name = "main" if seq == 0 else f"main-{seq}"
        chat.update_conversation(task_id, name, title=f"Main session {seq}")
        return jsonify({"seq": seq, "session": name, "created_at": datetime.now(UTC).isoformat(), "current": seq}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/tokens", methods=["GET"])
def api_exploration_tokens():
    """Return per-task token totals in the upstream dashboard shape."""
    from modules.loop import observability

    try:
        task_id = str(request.args.get("task", "") or "").strip()
        stats = observability.token_stats(task_id)
        return jsonify(
            {"workers": stats.get("by_member", []), "sessions": stats.get("by_task", []), "total": stats}
        ), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Finding traffic binding
# --------------------------------------------------------------------------


def _resolve_finding(identifier: str) -> tuple[str, int]:
    from modules.loop import finding_workflow

    task_hint = str(request.args.get("task") or request.args.get("context_task") or _body().get("task") or "").strip()
    return finding_workflow.resolve_finding(identifier, task_hint)


def _finding_bindings(task_id: str, node_id: int) -> list[dict[str, Any]]:
    from modules.lazy_loop import ExplorationGraph, TrafficLog

    graph = ExplorationGraph(task_id)
    traffic = TrafficLog(task_id)
    out: list[dict[str, Any]] = []
    for ref in traffic.evidence(node_id, graph):
        digest = str(ref.get("digest", "") or "")
        record = traffic.get(digest) or {}
        out.append(
            {
                "id": digest,
                "binding_id": digest,
                "digest": digest,
                "role": str(ref.get("role", "supporting") or "supporting"),
                "note": str(ref.get("note", "") or ""),
                "ts": float(ref.get("ts", 0.0) or 0.0),
                "snapshot": {
                    "command": str(record.get("command", "") or "")[:2000],
                    "preview": str(record.get("preview", "") or "")[:2000],
                    "bytes": int(record.get("bytes", 0) or 0),
                    "kind": str(record.get("kind", "") or ""),
                    "ts": float(record.get("ts", 0.0) or 0.0),
                },
            }
        )
    return out


def _traffic_response(task_id: str, node_id: int) -> dict[str, Any]:
    bindings = _finding_bindings(task_id, node_id)
    return {
        "finding_id": int(node_id),
        "task_id": task_id,
        "bindings": bindings,
        "traffic_refs": bindings,
        "version": len(bindings),
    }


@loop_compat_bp.route("/api/exploration/findings/<identifier>/traffic", methods=["GET"])
@loop_compat_bp.route("/api/loop/findings/<path:identifier>/traffic", methods=["GET"])
def api_finding_traffic_list(identifier: str):
    """List traffic/evidence bindings for one finding."""
    try:
        task_id, node_id = _resolve_finding(identifier)
        return jsonify(_traffic_response(task_id, node_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/findings/<identifier>/traffic", methods=["POST"])
@loop_compat_bp.route("/api/loop/findings/<path:identifier>/traffic", methods=["POST"])
@csrf_guard
def api_finding_traffic_bind(identifier: str):
    """Bind one or more traffic digests to a finding."""
    try:
        task_id, node_id = _resolve_finding(identifier)
        from modules.lazy_loop import ExplorationGraph, TrafficLog

        data = _body()
        refs = data.get("traffic_refs") or data.get("refs") or data.get("digests")
        if isinstance(refs, str):
            refs = [refs]
        if not isinstance(refs, list) or not refs:
            raise ValueError("traffic_refs is required")
        graph = ExplorationGraph(task_id)
        traffic = TrafficLog(task_id)
        bound = 0
        for ref in refs:
            if isinstance(ref, dict):
                digest = str(ref.get("digest") or ref.get("id") or "").strip()
                role = str(ref.get("role") or "supporting")
                note = str(ref.get("note") or "")
            else:
                digest, role, note = str(ref or "").strip(), "supporting", ""
            if not digest:
                continue
            if traffic.get(digest) is None:
                continue
            if traffic.bind(
                node_id,
                digest,
                graph,
                role=role
                if role in {"baseline", "proof", "verification", "supporting", "request", "response"}
                else "supporting",
                note=note,
            ):
                bound += 1
        payload = _traffic_response(task_id, node_id)
        payload["bound"] = bound
        return jsonify(payload), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/findings/<identifier>/traffic/order", methods=["PUT"])
@loop_compat_bp.route("/api/loop/findings/<path:identifier>/traffic/order", methods=["PUT"])
@csrf_guard
def api_finding_traffic_order(identifier: str):
    """Reorder bound traffic evidences for a finding."""
    try:
        task_id, node_id = _resolve_finding(identifier)
        from modules.lazy_loop import ExplorationGraph, TrafficLog

        data = _body()
        order = data.get("binding_ids") or data.get("order") or data.get("digests") or []
        if not isinstance(order, list):
            raise ValueError("binding_ids is required")
        if not TrafficLog(task_id).reorder_evidence(node_id, [str(item) for item in order], ExplorationGraph(task_id)):
            raise KeyError("finding not found")
        return jsonify(_traffic_response(task_id, node_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/findings/<identifier>/traffic/<binding_id>", methods=["PATCH", "DELETE"])
@loop_compat_bp.route("/api/loop/findings/<path:identifier>/traffic/<binding_id>", methods=["PATCH", "DELETE"])
@csrf_guard
def api_finding_traffic_item(identifier: str, binding_id: str):
    """Update role/note or delete one bound traffic evidence."""
    try:
        task_id, node_id = _resolve_finding(identifier)
        from modules.lazy_loop import ExplorationGraph, TrafficLog

        graph = ExplorationGraph(task_id)
        traffic = TrafficLog(task_id)
        node = graph.get(node_id)
        if node is None or node.kind != "finding":
            raise KeyError("finding not found")
        if request.method == "PATCH":
            data = _body()
            role = str(data.get("role") or "supporting")
            note = str(data.get("note") or "")
            if not traffic.bind(
                node_id,
                binding_id,
                graph,
                role=role
                if role in {"baseline", "proof", "verification", "supporting", "request", "response"}
                else "supporting",
                note=note,
            ):
                raise KeyError("binding not found")
        else:
            refs = [ref for ref in traffic.evidence(node_id, graph) if str(ref.get("digest")) != str(binding_id)]
            node.meta["traffic_refs"] = refs
            node.meta["evidence_version"] = int(node.meta.get("evidence_version", 1) or 1) + 1
            graph._persist()
        return jsonify(_traffic_response(task_id, node_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/findings/<identifier>/traffic/<binding_id>", methods=["GET"])
@loop_compat_bp.route("/api/loop/findings/<path:identifier>/traffic/<binding_id>", methods=["GET"])
def api_finding_traffic_detail(identifier: str, binding_id: str):
    """Return one traffic binding and the exchange preview."""
    try:
        task_id, node_id = _resolve_finding(identifier)
        for item in _finding_bindings(task_id, node_id):
            if str(item["binding_id"]) == str(binding_id):
                return jsonify(item), 200
        raise KeyError("binding not found")
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/exploration/findings/<identifier>/traffic/<binding_id>/body", methods=["GET"])
@loop_compat_bp.route("/api/loop/findings/<path:identifier>/traffic/<binding_id>/body", methods=["GET"])
def api_finding_traffic_body(identifier: str, binding_id: str):
    """Return the raw full body for one bound traffic evidence."""
    try:
        task_id, _node_id = _resolve_finding(identifier)
        from modules.lazy_loop import TrafficLog

        traffic = TrafficLog(task_id)
        if traffic.get(binding_id) is None:
            raise KeyError("binding not found")
        wire = traffic.wire(binding_id) or ""
        return Response(wire, mimetype="text/plain; charset=utf-8")
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Notify / MCP aliases
# --------------------------------------------------------------------------


@loop_compat_bp.route("/api/notify/meta", methods=["GET"])
def api_notify_meta_alias():
    """Return notification channel metadata and global settings."""
    from modules import notification_hub

    return jsonify(
        {
            "kinds": list(notification_hub.KINDS),
            "modes": sorted(notification_hub.MODES),
            "secret_keys": {kind: list(keys) for kind, keys in notification_hub.SECRET_KEYS.items()},
            "settings": notification_hub.set_settings({}),
        }
    ), 200


@loop_compat_bp.route("/api/notify/channels", methods=["GET"])
def api_notify_channels():
    """List notification channels."""
    from modules import notification_hub

    return jsonify({"channels": notification_hub.list_channels()}), 200


@loop_compat_bp.route("/api/notify/channels", methods=["POST"])
@csrf_guard
def api_notify_channel_create():
    """Create or update a notification channel."""
    from modules import notification_hub

    data = _body()
    try:
        channel_id = int(data.get("id") or 0)
        if channel_id:
            channel = notification_hub.update_channel(channel_id, data)
        else:
            channel = notification_hub.create_channel(
                str(data.get("name") or ""),
                str(data.get("kind") or ""),
                dict(data.get("config") or {}),
                enabled=bool(data.get("enabled", True)),
                mode=str(data.get("mode") or "realtime"),
                filter_spec=dict(data.get("filter") or {}),
                rate_per_min=int(data.get("rate_per_min") or 0),
            )
        return jsonify({"channel": channel}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/notify/channels/<int:channel_id>", methods=["PATCH", "DELETE"])
@csrf_guard
def api_notify_channel_edit(channel_id: int):
    """Update or delete one notification channel."""
    from modules import notification_hub

    try:
        if request.method == "DELETE":
            if not notification_hub.delete_channel(channel_id):
                raise KeyError(f"unknown channel: {channel_id}")
            return jsonify({"deleted": True}), 200
        return jsonify({"channel": notification_hub.update_channel(channel_id, _body())}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/notify/channels/<int:channel_id>/test", methods=["POST"])
@csrf_guard
def api_notify_channel_test_alias(channel_id: int):
    """Send a marked test notification."""
    from modules import notification_hub

    try:
        return jsonify({"delivery": notification_hub.test_channel(channel_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/notify/deliveries", methods=["GET"])
def api_notify_deliveries_alias():
    """List notification deliveries."""
    from modules import notification_hub

    return jsonify(
        {
            "deliveries": notification_hub.deliveries(
                limit=_int_arg("limit", 100, 1, 500),
                state=str(request.args.get("state", "") or ""),
                channel_id=_int_arg("channel_id", 0, 0, 10**9),
                event_kind=str(request.args.get("event_kind", "") or ""),
            ),
            "stats": notification_hub.stats(),
        }
    ), 200


@loop_compat_bp.route("/api/notify/deliveries/<int:delivery_id>/retry", methods=["POST"])
@csrf_guard
def api_notify_delivery_retry_alias(delivery_id: int):
    """Retry one notification delivery."""
    from modules import notification_hub

    try:
        return jsonify({"delivery": notification_hub.retry_delivery(delivery_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/mcp", methods=["GET"])
def api_mcp_list_alias():
    """List MCP servers, cached tools and stats."""
    from modules.loop import mcp_registry

    return jsonify(
        {"servers": mcp_registry.list_servers(), "tools": mcp_registry.cached_tools(), "stats": mcp_registry.stats()}
    ), 200


@loop_compat_bp.route("/api/mcp", methods=["POST"])
@csrf_guard
def api_mcp_save_alias():
    """Create or update one MCP server."""
    from modules.loop import mcp_registry

    data = _body()
    try:
        return jsonify({"server": mcp_registry.save_server(data, discover=bool(data.get("discover", False)))}), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/mcp/<server_id>", methods=["DELETE"])
@csrf_guard
def api_mcp_delete_alias(server_id: str):
    """Delete one MCP server."""
    from modules.loop import mcp_registry

    return jsonify({"deleted": mcp_registry.remove_server(server_id)}), 200


@loop_compat_bp.route("/api/mcp/<server_id>/tools", methods=["GET"])
def api_mcp_tools_alias(server_id: str):
    """Return cached tools for one MCP server."""
    from modules.loop import mcp_registry

    return jsonify({"tools": mcp_registry.cached_tools(server_id), "server": server_id}), 200


@loop_compat_bp.route("/api/mcp/<server_id>/refresh", methods=["POST"])
@csrf_guard
def api_mcp_refresh_alias(server_id: str):
    """Refresh cached tools for one MCP server."""
    from modules.loop import mcp_registry

    try:
        return jsonify(mcp_registry.discover_server(server_id, force=True)), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Skills filesystem manager
# --------------------------------------------------------------------------


@loop_compat_bp.route("/api/skills", methods=["POST"])
@csrf_guard
def api_skills_create():
    """Create one skill folder with a SKILL.md."""
    from modules.loop import skills_admin

    try:
        return jsonify(skills_admin.create_skill(_body())), 201
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/skills/upload", methods=["POST"])
@csrf_guard
def api_skills_upload_alias():
    """Upload a skill zip archive."""
    from modules.loop import skill_upload, skills_admin

    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "file is required"}), 400
    try:
        payload = upload.read(skill_upload.MAX_ZIP_BYTES + 1)
        overwrite = str(request.args.get("overwrite", "")).lower() == "true" or bool(request.form.get("overwrite"))
        name = str(request.form.get("name") or "").strip()
        return jsonify(skills_admin.upload_skill(payload, name=name, overwrite=overwrite)), 201
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/skills/<name>", methods=["DELETE"])
@csrf_guard
def api_skills_delete(name: str):
    """Delete one skill folder carrying SKILL.md."""
    from modules.loop import skills_admin

    try:
        return jsonify(skills_admin.delete_skill(name)), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/skills/<name>/meta", methods=["PUT"])
@csrf_guard
def api_skills_meta(name: str):
    """Update safe skill frontmatter fields."""
    from modules.loop import skills_admin

    try:
        return jsonify(skills_admin.update_skill_meta(name, _body())), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/skills/<name>/dirs", methods=["POST"])
@csrf_guard
def api_skills_mkdir(name: str):
    """Create a directory inside one skill."""
    from modules.loop import skills_admin

    try:
        return jsonify(skills_admin.create_dir(name, str(_body().get("path", "") or ""))), 201
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/skills/<name>/files", methods=["GET"])
def api_skills_files(name: str):
    """List files under one skill."""
    from modules.loop import skills_admin

    try:
        return jsonify(skills_admin.list_files(name)), 200
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/skills/<name>/files/<path:file>", methods=["GET", "PUT", "DELETE"])
@csrf_guard
def api_skills_file(name: str, file: str):
    """Read, write or delete one file inside a skill."""
    from modules.loop import skills_admin

    try:
        if request.method == "GET":
            return jsonify(skills_admin.read_file(name, file)), 200
        if request.method == "PUT":
            data = _body()
            return jsonify(skills_admin.write_file(name, file, str(data.get("content", "") or ""))), 200
        return jsonify(skills_admin.delete_path(name, file)), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Intercept pending/detail compatibility
# --------------------------------------------------------------------------


@loop_compat_bp.route("/api/intercept/pending/<item_id>", methods=["GET"])
def api_intercept_pending_detail(item_id: str):
    """Return one pending intercept ask by item id."""
    from modules.lazy_loop import InterceptQueue

    task_hint = str(request.args.get("task", "") or "").strip()
    try:
        task_ids = [task_hint] if task_hint else [str(row.get("task_id", "") or "") for row in _tasks().list()]
        for task_id in task_ids:
            if not task_id:
                continue
            for item in InterceptQueue(task_id).pending():
                if str(item.get("id", item.get("item_id", ""))) == str(item_id):
                    return jsonify({**item, "task_id": task_id}), 200
        raise KeyError(f"unknown pending item: {item_id}")
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/intercept/pending/<item_id>/decide", methods=["POST"])
@csrf_guard
def api_intercept_pending_decide(item_id: str):
    """Approve or deny one pending intercept ask."""
    from modules.lazy_loop import InterceptQueue

    data = _body()
    task_hint = str(data.get("task") or request.args.get("task") or "").strip()
    verdict = str(data.get("verdict") or data.get("decision") or "").strip().lower()
    if verdict in ("approve", "allow", "approved"):
        verdict = "approved"
    elif verdict in ("deny", "block", "denied"):
        verdict = "denied"
    if verdict not in ("approved", "denied"):
        return jsonify({"error": "verdict must be approved or denied"}), 400
    try:
        task_ids = [task_hint] if task_hint else [str(row.get("task_id", "") or "") for row in _tasks().list()]
        for task_id in task_ids:
            if not task_id:
                continue
            queue = InterceptQueue(task_id)
            for item in queue.pending():
                if str(item.get("id", item.get("item_id", ""))) == str(item_id):
                    ok = queue.decide(item.get("id", item.get("item_id")), verdict)
                    if ok:
                        return jsonify(
                            {"item_id": item_id, "verdict": verdict, "task_id": task_id, "decided": True}
                        ), 200
        raise KeyError(f"unknown or already decided pending item: {item_id}")
    except Exception as exc:
        return _error(exc)


@loop_compat_bp.route("/api/intercept/task/<task_id>", methods=["GET"])
def api_intercept_task_items(task_id: str):
    """Return intercept rules, pending asks and history for one task."""
    try:
        _require_task(task_id)
        from modules.loop import intercept_admin

        return jsonify(
            {
                "task_id": task_id,
                "pending": intercept_admin.pending_list(task_id),
                "rules": intercept_admin.list_rules(task_id),
                "asset_rules": intercept_admin.list_asset_rules(task_id),
            }
        ), 200
    except Exception as exc:
        return _error(exc)


__all__ = ["loop_compat_bp"]
