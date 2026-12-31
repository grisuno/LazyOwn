"""Loop security surfaces: runtime guard, intel hub, validation and evolution.

Every mutating route requires an operator session and the shared CSRF guard;
errors map to JSON status codes. The blueprint owns no policy logic and
delegates to the loop modules.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import time
from typing import Any

from flask import Blueprint, jsonify, request, send_file

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.security.csrf_flow import csrf_guard

loop_security_bp = Blueprint("loop_security", __name__)
_log = logging.getLogger("lazyc2.loop_security")
require_operator_session(loop_security_bp)


def _current_user() -> Any:
    """Return the authenticated operator object exposed by the session gate."""
    try:
        from lazyc2.blueprints import session_auth

        return getattr(session_auth, "current_user", None)
    except Exception as exc:
        _log.debug("current user lookup failed: %s", exc)
        return None


def _verified_principal() -> str:
    """Return a verified non-default operator identity, or an empty string."""
    try:
        user = _current_user()
        if getattr(user, "is_authenticated", False):
            username = str(getattr(user, "username", "") or "").strip()
            if username:
                return username
    except Exception as exc:
        _log.debug("principal lookup failed: %s", exc)
    try:
        from flask import session

        value = str(session.get("user") or session.get("username") or "").strip()
        if value:
            return value
    except Exception as exc:
        _log.debug("session principal lookup failed: %s", exc)
    return ""


def _principal() -> str:
    """Return the verified operator identity for audit and RBAC decisions."""
    return _verified_principal() or "unknown"


def _identity() -> tuple[str, str]:
    """Resolve the caller's loop RBAC role, bootstrapping first admin once."""
    from modules.loop import rbac

    name = _verified_principal()
    if not name:
        return "unverified", "viewer"
    role = rbac.account_role(name)
    if role:
        return name, role
    if not rbac.bootstrap_completed():
        if not rbac.list_accounts(active_only=False):
            try:
                if rbac.bootstrap_admin_once(name):
                    return name, "admin"
            except Exception as exc:
                _log.warning("admin bootstrap failed for %s: %s", name, exc)
            if not rbac.bootstrap_completed():
                return name, "viewer"
        else:
            try:
                rbac.bootstrap_admin_once(name)
            except Exception as exc:
                _log.warning("admin bootstrap flag failed for %s: %s", name, exc)
    raw = ""
    try:
        raw = str(getattr(_current_user(), "role", "") or "").strip().lower()
    except Exception:
        raw = ""
    mapping = {
        "admin": "admin",
        "security_admin": "security_admin",
        "security_operator": "security_operator",
        "approver": "approver",
        "operator": "operator",
        "auditor": "auditor",
        "viewer": "viewer",
        "user": "operator",
    }
    return name, mapping.get(raw, "viewer")


def _require(permission: str) -> str:
    """Authorize the current caller for one RBAC permission."""
    from modules.loop import rbac

    name, role = _identity()
    if not rbac.role_allows(role, permission):
        raise PermissionError(f"{name} ({role}) lacks permission '{permission}'")
    return name


def permission_denied_response(permission: str):
    """Return a JSON 403 response when the caller lacks ``permission``.

    Args:
        permission: Required recycle permission name.

    Returns:
        A Flask response tuple on denial, otherwise ``None``.
    """
    try:
        _require(permission)
    except PermissionError as exc:
        return _error(exc)
    return None


def perm(permission: str):
    """Route decorator enforcing one loop RBAC permission."""

    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                _require(permission)
            except PermissionError as exc:
                return _error(exc)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def _body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _check_csrf():
    """Enforce the shared CSRF policy on a mutating branch of a mixed route."""
    from lazyc2.security.csrf_flow import csrf_denied_response_for_app

    return csrf_denied_response_for_app()


def _error(exc: Exception):
    detail = str(exc).strip("'") or "not found"
    if isinstance(exc, KeyError):
        return jsonify({"error": detail}), 404
    if isinstance(exc, PermissionError):
        detail = str(exc)
        return jsonify({"error": detail}), 403
    if isinstance(exc, ValueError):
        detail = str(exc) or "invalid request"
        return jsonify({"error": detail}), 400
    detail = f"{type(exc).__name__}: {str(exc)[:200]}"
    return jsonify({"error": detail}), 500


@loop_security_bp.route("/api/loop/security/state", methods=["GET"])
@perm("read")
def api_loop_security_state():
    """Return runtime guard, egress and approval state."""
    try:
        from modules.loop import anti_trap, egress_guard, rbac, runtime_risk, safety_lab

        return jsonify(
            {
                "emergency_stop": runtime_risk.emergency_stop_active(),
                "session_epoch": runtime_risk.session_epoch(),
                "exceptions": runtime_risk.list_exceptions(),
                "events": runtime_risk.recent_events(limit=50),
                "egress": {"config": egress_guard.config(), "refusals": egress_guard.refusals(limit=50)},
                "approvals": rbac.ApprovalWorkflow().list(),
                "accounts": rbac.list_accounts(),
                "safety_lab": safety_lab.recent_runs(limit=5),
                "anti_trap": {"module": anti_trap.__name__},
            }
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/emergency", methods=["POST"])
@csrf_guard
@perm("emergency_stop")
def api_loop_security_emergency():
    """Engage or release the loop-wide emergency stop."""
    from modules.loop import runtime_risk

    data = _body()
    actor = _principal()
    reason = str(data.get("reason") or "")
    try:
        if str(data.get("action") or "") == "release":
            return jsonify(runtime_risk.release_emergency_stop(actor, reason)), 200
        return jsonify(runtime_risk.engage_emergency_stop(actor, reason)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/exceptions", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_security_exceptions():
    """Add or clear time-boxed runtime guard exceptions."""
    from modules.loop import runtime_risk

    data = _body()
    try:
        if str(data.get("action") or "add") == "clear":
            return jsonify(
                {"cleared": runtime_risk.clear_exceptions(expired_only=bool(data.get("expired_only", False)))}
            ), 200
        expires_in = float(data.get("expires_in_sec", 300) or 300)
        entry = runtime_risk.add_exception(
            str(data.get("scope") or ""),
            time.time() + max(1.0, expires_in),
            str(data.get("reason") or ""),
            _principal(),
        )
        return jsonify({"exception": entry}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/taint", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_security_taint():
    """Taint or clear one task after untrusted-content review."""
    from modules.loop import runtime_risk

    data = _body()
    task_id = str(data.get("task") or data.get("task_id") or "")
    try:
        if str(data.get("action") or "taint") == "clear":
            return jsonify(
                {"cleared": runtime_risk.clear_task_taint(task_id), "tainted": runtime_risk.is_task_tainted(task_id)}
            ), 200
        return jsonify(runtime_risk.taint_task(task_id, str(data.get("reason") or ""), _principal())), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel", methods=["GET"])
@perm("read")
def api_loop_intel():
    """Return threat-intel feeds, rules, indicators, quarantine and sync runs."""
    from modules.loop import threat_intel_hub

    return jsonify(
        {
            "feeds": threat_intel_hub.list_feeds(),
            "rules": threat_intel_hub.list_rules(),
            "indicators": threat_intel_hub.list_indicators(),
            "quarantine": threat_intel_hub.quarantine_rows(),
            "sync_runs": threat_intel_hub.sync_runs(),
        }
    ), 200


@loop_security_bp.route("/api/loop/intel/feed", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_feed():
    """Register a feed with license and trust level."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        feed = threat_intel_hub.register_feed(
            str(data.get("name") or ""),
            str(data.get("url") or ""),
            str(data.get("license") or ""),
            str(data.get("trust_level") or "untrusted"),
        )
        return jsonify({"feed": feed}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/import", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_import():
    """Import feed content into quarantine/draft rules."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        result = threat_intel_hub.import_content(
            int(data.get("feed_id") or 0), str(data.get("content") or ""), str(data.get("format") or "auto")
        )
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/approve", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_approve():
    """Approve a draft rule into active status."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        rule = threat_intel_hub.approve_rule(int(data.get("rule_id") or 0), _principal(), str(data.get("reason") or ""))
        return jsonify({"rule": rule}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/rollback", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_rollback():
    """Append a rollback version restoring the previous active rule body."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        rule = threat_intel_hub.rollback_rule(
            int(data.get("rule_id") or 0), _principal(), str(data.get("reason") or "")
        )
        return jsonify({"rule": rule}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/safety-lab", methods=["GET", "POST"])
@csrf_guard
@perm("read")
def api_loop_safety_lab():
    """Run or inspect the adversarial safety lab."""
    from modules.loop import safety_lab

    if request.method == "GET":
        return jsonify({"catalogue": safety_lab.catalogue(), "runs": safety_lab.recent_runs()}), 200
    try:
        _require("run_task")
        return jsonify(safety_lab.run_lab(record=True)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/validation/plans", methods=["GET", "POST"])
@csrf_guard
@perm("read")
def api_loop_validation_plans():
    """List or create detection validation plans."""
    from modules.loop import detection_validation as dv

    if request.method == "GET":
        return jsonify({"plans": dv.list_plans()}), 200
    data = _body()
    try:
        _require("run_task")
        plan = dv.create_plan(
            str(data.get("owner") or _principal()),
            str(data.get("name") or ""),
            float(data.get("window_start") or 0),
            float(data.get("window_end") or 0),
            list(data.get("scope") or []),
            list(data.get("stop_conditions") or []),
            str(data.get("detector") or ""),
        )
        return jsonify({"plan": plan}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/validation/plans/<int:plan_id>/<action>", methods=["POST"])
@csrf_guard
@perm("read")
def api_loop_validation_action(plan_id: int, action: str):
    """Submit/approve/start/stop/import a detection validation plan."""
    from modules.loop import detection_validation as dv

    data = _body()
    try:
        if action == "approve":
            _require("approve")
            result = dv.approve_plan(plan_id, _principal(), str(data.get("reason") or ""))
        elif action in ("submit", "run", "stop", "import"):
            _require("run_task")
            if action == "submit":
                result = dv.submit_plan(plan_id)
            elif action == "run":
                result = dv.start_run(plan_id, _principal())
            elif action == "stop":
                result = dv.stop_run(int(data.get("run_id") or 0), str(data.get("reason") or ""))
            else:
                result = dv.import_results(
                    plan_id,
                    str(data.get("content") or ""),
                    str(data.get("format") or "jsonl"),
                    int(data.get("run_id") or 0),
                )
        elif action == "metrics":
            _require("read")
            result = dv.compute_metrics(plan_id)
        else:
            return jsonify({"error": "unknown action"}), 400
        return jsonify({"result": result}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/evolution/releases", methods=["GET"])
@perm("read")
def api_loop_evolution_releases():
    """List signed security evolution releases and key rotations."""
    from modules.loop import security_evolution

    return jsonify({"releases": security_evolution.list_releases()}), 200


@loop_security_bp.route("/api/loop/evolution/proposals", methods=["GET", "POST"])
@csrf_guard
@perm("read")
def api_loop_evolution_proposals():
    """List or create evolution proposals."""
    from modules.loop import security_evolution

    if request.method == "GET":
        return jsonify(
            {
                "findings": security_evolution.list_findings(),
                "proposals": security_evolution.list_proposals(),
            }
        ), 200
    data = _body()
    try:
        _require("run_task")
        proposal = security_evolution.create_proposal(
            _principal(),
            str(data.get("title") or ""),
            list(data.get("finding_ids") or []),
            str(data.get("test_plan") or ""),
            str(data.get("rollback_plan") or ""),
            dict(data.get("payload") or {}),
        )
        return jsonify({"proposal": proposal}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/evolution/proposals/<int:proposal_id>/<action>", methods=["POST"])
@csrf_guard
@perm("read")
def api_loop_evolution_proposal_action(proposal_id: int, action: str):
    """Submit, approve or release one evolution proposal."""
    from modules.loop import security_evolution

    data = _body()
    try:
        if action in ("submit",):
            _require("run_task")
            result = security_evolution.submit_proposal(proposal_id)
        elif action in ("approve", "reject"):
            _require("approve")
            if action == "approve":
                result = security_evolution.approve_proposal(proposal_id, _principal(), str(data.get("reason") or ""))
            else:
                result = security_evolution.reject_proposal(proposal_id, _principal(), str(data.get("reason") or ""))
        elif action == "release":
            _require("manage_releases")
            result = security_evolution.create_release(
                proposal_id,
                str(data.get("version") or ""),
                _principal(),
                dict(data.get("payload") or {}),
                validation_plan_id=int(data["validation_plan_id"]) if data.get("validation_plan_id") else None,
            )
        elif action == "gate":
            _require("read")
            result = security_evolution.regression_gate(proposal_id)
        else:
            return jsonify({"error": "unknown action"}), 400
        return jsonify({"result": result}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/audit/export", methods=["POST"])
@csrf_guard
@perm("audit_export")
def api_loop_audit_export():
    """Export one task's hash-chained audit timeline."""
    from modules.loop_audit import LoopAudit

    data = _body()
    try:
        audit = LoopAudit(str(data.get("task") or data.get("task_id") or ""))
        result = audit.export(
            str(data.get("format") or "jsonl"), filters=dict(data.get("filters") or {}), actor=_principal()
        )
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/workspace/list", methods=["GET"])
@perm("read")
def api_loop_workspace_list():
    """List one directory in the safe task workspace."""
    from modules.loop import workspace

    try:
        return jsonify(workspace.list_dir(str(request.args.get("path") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/workspace/read", methods=["GET"])
@perm("read")
def api_loop_workspace_read():
    """Read one UTF-8 workspace file."""
    from modules.loop import workspace

    try:
        return jsonify(workspace.read_text(str(request.args.get("path") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/workspace/write", methods=["POST"])
@csrf_guard
@perm("run_task")
def api_loop_workspace_write():
    """Write one workspace file atomically."""
    from modules.loop import workspace

    data = _body()
    try:
        result = workspace.write_text(str(data.get("path") or ""), str(data.get("content") or ""))
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/workspace/mkdir", methods=["POST"])
@csrf_guard
@perm("run_task")
def api_loop_workspace_mkdir():
    """Create one workspace directory."""
    from modules.loop import workspace

    data = _body()
    try:
        return jsonify(workspace.mkdir(str(data.get("path") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/workspace/delete", methods=["POST"])
@csrf_guard
@perm("run_task")
def api_loop_workspace_delete():
    """Delete one workspace entry when deletion is enabled."""
    from modules.loop import workspace

    data = _body()
    try:
        return jsonify(workspace.delete(str(data.get("path") or ""), recursive=bool(data.get("recursive", False)))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/workspace/download", methods=["GET"])
@perm("read")
def api_loop_workspace_download():
    """Download one workspace file."""
    from modules.loop import workspace

    try:
        path, name = workspace.file_path(str(request.args.get("path") or ""))
        root = os.path.realpath(str(workspace.resolve_path("")))
        resolved = os.path.realpath(str(path))
    except Exception as exc:
        return _error(exc)
    if not resolved.startswith(root + os.sep):
        return jsonify({"error": "workspace path escapes the workspace root"}), 400
    return send_file(resolved, as_attachment=True, download_name=name, max_age=0)


@loop_security_bp.route("/api/loop/workspace/upload", methods=["POST"])
@csrf_guard
@perm("run_task")
def api_loop_workspace_upload():
    """Upload one workspace file (max size from workspace config)."""
    from modules.loop import workspace

    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "file is required"}), 400
    target = str(request.form.get("path") or "").strip() or str(upload.filename or "").strip()
    if not target:
        return jsonify({"error": "path is required"}), 400
    try:
        data = upload.read(workspace.max_file_bytes() + 1)
        return jsonify(workspace.write_bytes(target, data)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/builtin", methods=["GET"])
@perm("read")
def api_loop_intel_builtin():
    """Return the built-in LazyOwn detection pack summary."""
    from modules.loop import detection_pack

    return jsonify(detection_pack.catalogue()), 200


@loop_security_bp.route("/api/loop/intel/builtin/import", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_builtin_import():
    """Import the built-in detection pack into quarantine/draft rules."""
    from modules.loop import detection_pack

    data = _body()
    try:
        return jsonify(detection_pack.import_builtin(actor=_principal())), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/skills/upload", methods=["POST"])
@csrf_guard
@perm("run_task")
def api_loop_skills_upload():
    """Import one uploaded skill zip into the skills directory."""
    from modules.loop import skill_upload

    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "file is required"}), 400
    try:
        payload = upload.read(skill_upload.MAX_ZIP_BYTES + 1)
        name = str(request.form.get("name") or "").strip()
        return jsonify(skill_upload.import_zip(payload, name=name)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/triage", methods=["POST"])
@csrf_guard
@perm("read")
def api_loop_security_triage():
    """Run the read-only host triage checks against local state or dumps."""
    from modules.loop import host_triage

    data = _body()
    log_paths = data.get("log_paths") or []
    if isinstance(log_paths, str):
        log_paths = [item.strip() for item in log_paths.split(",") if item.strip()]
    try:
        result = host_triage.run_triage(
            sessions_dir=data.get("sessions_dir") or None,
            ports_from=str(data.get("ports_from") or ""),
            log_paths=[str(item) for item in log_paths] if isinstance(log_paths, list) else [],
            proc_from=str(data.get("proc_from") or ""),
            scan_proc=bool(data.get("scan_proc", True)),
        )
        return jsonify(result), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/accounts", methods=["GET"])
@perm("read")
def api_loop_security_accounts():
    """Return RBAC accounts, roles and recent account audit rows."""
    from modules.loop import rbac

    return jsonify(
        {
            "accounts": rbac.list_accounts(active_only=False),
            "roles": list(rbac.ROLES),
            "permissions": {role: sorted(perms) for role, perms in rbac.PERMISSIONS.items()},
            "audit": rbac.audit_rows(limit=50),
        }
    ), 200


@loop_security_bp.route("/api/loop/security/accounts", methods=["POST"])
@csrf_guard
@perm("manage_accounts")
def api_loop_security_accounts_set():
    """Create, re-role, enable or disable an RBAC account."""
    from modules.loop import rbac

    data = _body()
    try:
        account = rbac.register_account(
            str(data.get("name") or ""),
            str(data.get("role") or "viewer"),
            active=bool(data.get("active", True)),
        )
        rbac._audit(_principal(), "account_upsert_by", str(account.get("name", "")), str(account.get("role", "")))
        return jsonify({"account": account}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/notify", methods=["GET"])
@perm("read")
def api_loop_notify():
    """Return notification channels, deliveries, stats and channel metadata."""
    from modules import notification_hub

    return jsonify(
        {
            "channels": notification_hub.list_channels(),
            "deliveries": notification_hub.deliveries(limit=100),
            "stats": notification_hub.stats(),
            "kinds": list(notification_hub.KINDS),
            "modes": sorted(notification_hub.MODES),
            "secret_keys": {kind: list(keys) for kind, keys in notification_hub.SECRET_KEYS.items()},
            "settings": notification_hub.set_settings({}),
        }
    ), 200


@loop_security_bp.route("/api/loop/notify/meta", methods=["GET"])
def api_loop_notify_meta():
    """Return notification channel metadata and current settings."""
    from modules import notification_hub

    return jsonify(
        {
            "kinds": list(notification_hub.KINDS),
            "modes": sorted(notification_hub.MODES),
            "secret_keys": {kind: list(keys) for kind, keys in notification_hub.SECRET_KEYS.items()},
            "settings": notification_hub.set_settings({}),
        }
    ), 200


@loop_security_bp.route("/api/loop/notify/channels", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_notify_channel():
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


@loop_security_bp.route("/api/loop/notify/channels/<int:channel_id>/delete", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_notify_channel_delete(channel_id: int):
    """Delete one notification channel."""
    from modules import notification_hub

    try:
        if not notification_hub.delete_channel(channel_id):
            raise KeyError(f"unknown channel: {channel_id}")
        return jsonify({"deleted": True}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/notify/channels/<int:channel_id>/test", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_notify_channel_test(channel_id: int):
    """Send a marked test event through one channel."""
    from modules import notification_hub

    try:
        return jsonify({"delivery": notification_hub.test_channel(channel_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/notify/deliveries", methods=["GET"])
@perm("read")
def api_loop_notify_deliveries():
    """Return notification delivery rows."""
    from modules import notification_hub

    return jsonify(
        {
            "deliveries": notification_hub.deliveries(
                limit=int(request.args.get("limit") or 100),
                state=str(request.args.get("state") or ""),
                channel_id=int(request.args.get("channel_id") or 0),
                event_kind=str(request.args.get("event_kind") or ""),
            ),
            "stats": notification_hub.stats(),
        }
    ), 200


@loop_security_bp.route("/api/loop/notify/flush", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_notify_flush():
    """Flush pending digest notifications now."""
    from modules import notification_hub

    try:
        return jsonify({"deliveries": notification_hub.flush_digest(force=True)}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/notify/settings", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_notify_settings():
    """Update global notification enabled/digest settings."""
    from modules import notification_hub

    try:
        return jsonify(notification_hub.set_settings(_body())), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/policy", methods=["GET", "POST", "PUT"])
@perm("read")
def api_loop_security_policy():
    """Read or update the persisted runtime guard policy."""
    from modules.loop import runtime_risk

    if request.method == "GET":
        return jsonify({"policy": runtime_risk.policy()}), 200
    denied = _check_csrf()
    if denied:
        return denied
    try:
        _require("manage_policy")
        data = _body()
        policy = runtime_risk.set_policy(
            data.get("policy") if isinstance(data.get("policy"), dict) else data,
            _principal(),
            str(data.get("reason") or ""),
        )
        return jsonify({"policy": policy}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/egress", methods=["GET", "POST", "PUT"])
@perm("read")
def api_loop_security_egress():
    """Read or update the outbound egress allowlist policy."""
    from modules.loop import egress_guard

    if request.method == "GET":
        return jsonify({"config": egress_guard.config(), "refusals": egress_guard.refusals(limit=100)}), 200
    denied = _check_csrf()
    if denied:
        return denied
    try:
        _require("manage_policy")
        data = _body()
        patch = data.get("config") if isinstance(data.get("config"), dict) else data
        return jsonify({"config": egress_guard.set_config(patch, _principal(), str(data.get("reason") or ""))}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/decisions", methods=["GET"])
@perm("read")
def api_loop_security_decisions():
    """List runtime policy decisions with optional filters."""
    from modules.loop import runtime_risk

    return jsonify(
        {
            "decisions": runtime_risk.decisions(
                limit=int(request.args.get("limit") or 100),
                policy_name=str(request.args.get("policy") or ""),
                action=str(request.args.get("action") or ""),
            ),
            "summary": runtime_risk.decision_summary(),
        }
    ), 200


@loop_security_bp.route("/api/loop/security/anti-trap", methods=["POST"])
@csrf_guard
@perm("read")
def api_loop_security_anti_trap():
    """Evaluate anti-trap checks for one target observation set."""
    from modules.loop import anti_trap

    data = _body()
    try:
        target = str(data.get("target") or "").strip()
        if not target:
            raise ValueError("target is required")
        checks = data.get("checks") if isinstance(data.get("checks"), dict) else data
        checks = {key: value for key, value in checks.items() if key != "target"}
        return jsonify(anti_trap.assess_target(target, **checks)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/audit/events", methods=["GET"])
@perm("audit_export")
def api_loop_audit_events():
    """Return filtered hash-chained audit events for one task."""
    from modules import loop_audit

    task_id = str(request.args.get("task") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    return jsonify(
        {
            "task": task_id,
            "events": loop_audit.events(
                task_id,
                limit=int(request.args.get("limit") or 200),
                kind=str(request.args.get("kind") or ""),
                query=str(request.args.get("q") or ""),
            ),
        }
    ), 200


@loop_security_bp.route("/api/loop/audit/verify", methods=["GET"])
@perm("audit_export")
def api_loop_audit_verify():
    """Verify one task's audit hash chain."""
    from modules import loop_audit

    task_id = str(request.args.get("task") or "").strip()
    if not task_id:
        return jsonify({"error": "task is required"}), 400
    return jsonify(loop_audit.verify_task(task_id)), 200


@loop_security_bp.route("/api/loop/audit/health", methods=["GET"])
@perm("read")
def api_loop_audit_health():
    """Return audit file and chain health counters."""
    from modules import loop_audit

    return jsonify(loop_audit.health()), 200


@loop_security_bp.route("/api/loop/audit/timeline/<task_id>", methods=["GET"])
@perm("audit_export")
def api_loop_audit_timeline(task_id: str):
    """Return merged timeline rows for one task."""
    from modules import loop_audit

    limit = max(1, min(2000, int(request.args.get("limit") or 500)))
    return jsonify({"task_id": task_id, "events": loop_audit.timeline(task_id)[-limit:]}), 200


@loop_security_bp.route("/api/loop/intel/feed/<int:feed_id>/enabled", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_feed_enabled(feed_id: int):
    """Enable or disable one intelligence feed."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        feed = threat_intel_hub.set_feed_active(
            feed_id, bool(data.get("enabled", True)), _principal(), str(data.get("reason") or "")
        )
        return jsonify({"feed": feed}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/revise", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_revise():
    """Append a new draft version for an existing rule."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        rule = threat_intel_hub.revise_rule(
            int(data.get("rule_id") or 0), str(data.get("body") or ""), _principal(), str(data.get("reason") or "")
        )
        return jsonify({"rule": rule}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/rules/<int:rule_id>", methods=["GET"])
@perm("read")
def api_loop_intel_rule(rule_id: int):
    """Return one rule with its full version history."""
    from modules.loop import threat_intel_hub

    rule = threat_intel_hub.get_rule(rule_id)
    if rule is None:
        return jsonify({"error": "rule not found"}), 404
    return jsonify({"rule": rule}), 200


@loop_security_bp.route("/api/loop/intel/rules/<int:rule_id>/transition", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_rule_transition(rule_id: int):
    """Transition a rule through its lifecycle."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        rule = threat_intel_hub.transition_rule(
            rule_id, str(data.get("status") or ""), _principal(), str(data.get("reason") or "")
        )
        return jsonify({"rule": rule}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/rules/<int:rule_id>/versions", methods=["GET"])
@perm("read")
def api_loop_intel_rule_versions(rule_id: int):
    """Return immutable version history with rule bodies."""
    from modules.loop import threat_intel_hub

    try:
        return jsonify({"versions": threat_intel_hub.rule_versions(rule_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/intel/rules/<int:rule_id>/versions/<int:version>", methods=["GET"])
@perm("read")
def api_loop_intel_rule_version(rule_id: int, version: int):
    """Return one immutable rule version body."""
    from modules.loop import threat_intel_hub

    try:
        rows = threat_intel_hub.rule_versions(rule_id)
    except KeyError:
        return jsonify({"error": "rule not found"}), 404
    match = next((row for row in rows if int(row.get("version", 0) or 0) == int(version)), None)
    if match is None:
        return jsonify({"error": "version not found"}), 404
    return jsonify({"version": match}), 200


@loop_security_bp.route("/api/loop/intel/sources/<int:feed_id>/sync-runs", methods=["GET"])
def api_loop_intel_feed_sync_runs(feed_id: int):
    """Return recent sync runs for one intelligence feed."""
    from modules.loop import threat_intel_hub

    limit = max(1, min(200, int(request.args.get("limit", 50) or 50)))
    rows = [row for row in threat_intel_hub.sync_runs(limit=500) if int(row.get("feed_id", 0) or 0) == int(feed_id)]
    return jsonify({"runs": rows[:limit], "feed_id": feed_id}), 200


@loop_security_bp.route("/api/loop/intel/stix/objects", methods=["GET"])
@perm("read")
def api_loop_intel_stix_objects():
    """Return STIX quarantine/import rows filtered by status."""
    from modules.loop import threat_intel_hub

    status = str(request.args.get("status", "") or "")
    rows = [
        row for row in threat_intel_hub.quarantine_rows(limit=500) if "stix" in str(row.get("content_type", "")).lower()
    ]
    if status:
        rows = [row for row in rows if str(row.get("status", "")) == status]
    return jsonify({"objects": rows, "total": len(rows)}), 200


@loop_security_bp.route("/api/loop/intel/quarantine/<int:quarantine_id>/<action>", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def api_loop_intel_quarantine_action(quarantine_id: int, action: str):
    """Promote or reject a quarantined import."""
    from modules.loop import threat_intel_hub

    if action not in ("promote", "reject"):
        return jsonify({"error": "action must be promote or reject"}), 400
    data = _body()
    try:
        return jsonify(
            threat_intel_hub.resolve_quarantine(
                quarantine_id, action == "promote", _principal(), str(data.get("reason") or "")
            )
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/validation/runs", methods=["GET"])
@perm("read")
def api_loop_validation_runs():
    """List validation runs."""
    from modules.loop import detection_validation as dv

    return jsonify(
        {"runs": dv.list_runs(int(request.args.get("plan") or 0), int(request.args.get("limit") or 50))}
    ), 200


@loop_security_bp.route("/api/loop/validation/plans/<int:plan_id>/report", methods=["GET"])
@perm("read")
def api_loop_validation_report(plan_id: int):
    """Return plan, metrics, runs, records and import errors."""
    from modules.loop import detection_validation as dv

    try:
        return jsonify(dv.report(plan_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/validation/runs/<int:run_id>/findings", methods=["POST"])
@csrf_guard
@perm("run_task")
def api_loop_validation_findings(run_id: int):
    """Turn missed/false-positive validation rows into evolution findings."""
    from modules.loop import security_evolution

    try:
        findings = security_evolution.findings_from_validation(run_id)
        return jsonify({"findings": findings, "created": len(findings)}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/evolution/findings", methods=["GET", "POST"])
@perm("read")
def api_loop_evolution_findings():
    """List or create evolution findings."""
    from modules.loop import security_evolution

    if request.method == "GET":
        return jsonify({"findings": security_evolution.list_findings(limit=int(request.args.get("limit") or 100))}), 200
    denied = _check_csrf()
    if denied:
        return denied
    data = _body()
    try:
        _require("run_task")
        finding = security_evolution.record_finding(
            str(data.get("kind") or "other"), str(data.get("detail") or ""), str(data.get("source") or "manual")
        )
        return jsonify({"finding": finding}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/evolution/findings/from-validation/<int:run_id>", methods=["POST"])
@csrf_guard
@perm("run_task")
def api_loop_evolution_findings_from_validation(run_id: int):
    """Create evolution findings from one validation run."""
    from modules.loop import security_evolution

    try:
        findings = security_evolution.findings_from_validation(run_id)
        return jsonify({"findings": findings, "created": len(findings)}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/evolution/release-key", methods=["GET"])
@perm("read")
def api_loop_evolution_release_key():
    """Return current/next release signing keys and rotations."""
    from modules.loop import security_evolution

    try:
        return jsonify(security_evolution.release_key_status()), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/evolution/release-key/rotate", methods=["POST"])
@csrf_guard
@perm("manage_releases")
def api_loop_evolution_release_key_rotate():
    """Promote the announced successor signing key."""
    from modules.loop import security_evolution

    try:
        return jsonify(security_evolution.rotate_key(_principal(), reason=str(_body().get("reason") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/evolution/releases/<version>/<action>", methods=["GET", "POST"])
@perm("read")
def api_loop_evolution_release_action(version: str, action: str):
    """Verify, diff, download or roll back one release."""
    from flask import Response

    from modules.loop import security_evolution

    if request.method != "GET":
        denied = _check_csrf()
        if denied:
            return denied
    try:
        if action == "verify":
            return jsonify(security_evolution.verify_release(version)), 200
        if action == "package":
            return jsonify(security_evolution.release_package(version)), 200
        if action == "diff":
            other = str(request.args.get("other") or request.args.get("against") or "")
            if not other:
                raise ValueError("other version is required")
            return jsonify(security_evolution.version_diff(other, version)), 200
        if action == "rollback":
            _require("manage_releases")
            return jsonify(
                security_evolution.rollback_release(version, _principal(), str(_body().get("reason") or ""))
            ), 200
        if action == "download":
            package = security_evolution.release_package(version)
            return Response(
                json.dumps(package, ensure_ascii=False, indent=2),
                mimetype="application/json",
                headers={"Content-Disposition": f'attachment; filename="lazyown-release-{version}.json"'},
            )
        return jsonify({"error": "unknown action"}), 400
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/accounts/<name>/delete", methods=["POST"])
@csrf_guard
@perm("manage_accounts")
def api_loop_security_account_delete(name: str):
    """Delete one named RBAC account."""
    from modules.loop import rbac

    try:
        removed = rbac.delete_account(name, _principal())
        return jsonify({"deleted": removed, "name": name}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/notify/deliveries/<int:delivery_id>/retry", methods=["POST"])
@csrf_guard
@perm("manage_policy")
def api_loop_notify_delivery_retry(delivery_id: int):
    """Retry one recorded notification delivery."""
    from modules import notification_hub

    try:
        return jsonify({"delivery": notification_hub.retry_delivery(delivery_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_bp.route("/api/loop/security/asset-rules", methods=["GET", "POST"])
@perm("read")
def api_loop_security_asset_rules():
    """List, add, toggle or remove asset gate rules."""
    from modules.loop import state as loop_state

    task_id = str(request.args.get("task") or _body().get("task") or "").strip()
    gate = loop_state.AssetGate(task_id)
    if request.method == "GET":
        return jsonify(gate.list_rules()), 200
    denied = _check_csrf()
    if denied:
        return denied
    data = _body()
    action = str(data.get("op") or data.get("action") or "add").strip().lower()
    try:
        if action == "add":
            _require("manage_policy")
            if not task_id and str(data.get("rule_action") or "block") == "allow":
                raise ValueError("allow rules require a task")
            expires_at = float(data.get("expires_at") or 0.0)
            if expires_at and expires_at <= time.time():
                raise ValueError("expires_at must be in the future")
            rule = gate.add(
                str(data.get("kind") or "any"),
                str(data.get("pattern") or ""),
                str(data.get("note") or ""),
                str(data.get("rule_action") or "block"),
                expires_at=expires_at,
            )
            return jsonify({"rule": rule, "rules": gate.list_rules()["rules"]}), 200
        if action == "remove":
            _require("manage_policy")
            rule_id = int(data.get("id") or 0)
            removed = gate.remove(rule_id, str(data.get("rule_action") or "block"))
            return jsonify({"removed": removed, "rules": gate.list_rules()["rules"]}), 200
        if action == "toggle":
            _require("manage_policy")
            changed = gate.set_enabled(
                int(data.get("id") or 0), str(data.get("rule_action") or "block"), bool(data.get("enabled", True))
            )
            return jsonify({"changed": changed, "rules": gate.list_rules()["rules"]}), 200
        raise ValueError("unknown asset rule action")
    except Exception as exc:
        return _error(exc)


__all__ = ["loop_security_bp"]
