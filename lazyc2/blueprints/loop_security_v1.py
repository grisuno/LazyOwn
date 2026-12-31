"""Upstream-compatible `/api/v1/security/*` surface.

Maps the versioned security API (threat intel, RBAC users, runtime policy,
audit events, safety lab, detection validation and evolution) onto the native
LazyOwn loop modules. Authentication and CSRF reuse the shared operator
session middleware; every mutating route is permission-gated.
"""

from __future__ import annotations

import csv
import io
import json
import time
from datetime import datetime
from typing import Any

from flask import Blueprint, Response, jsonify, request

from lazyc2.blueprints.loop_security import _body, _error, _principal, perm
from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.security.csrf_flow import csrf_guard

loop_security_v1_bp = Blueprint("loop_security_v1", __name__)
require_operator_session(loop_security_v1_bp)


def _int_arg(name: str, default: int, low: int = 0, high: int = 100000) -> int:
    try:
        value = int(request.args.get(name, default) or default)
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def _time_value(value: Any) -> float:
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return float(text)


def _requested_feed(data: dict[str, Any]) -> int:
    raw = data.get("source_id", data.get("feed_id", 0))
    try:
        feed_id = int(raw or 0)
    except (TypeError, ValueError):
        feed_id = 0
    if feed_id <= 0:
        from modules.loop import threat_intel_hub

        feed_id = int(threat_intel_hub.ensure_default_feed().get("id", 0) or 0)
    return feed_id


# --------------------------------------------------------------------------
# Threat intelligence hub
# --------------------------------------------------------------------------


@loop_security_v1_bp.route("/api/v1/security/sources", methods=["GET"])
@perm("read")
def sec_list_sources():
    """List registered intelligence feeds."""
    from modules.loop import threat_intel_hub

    return jsonify({"sources": threat_intel_hub.list_feeds()}), 200


@loop_security_v1_bp.route("/api/v1/security/sources", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_create_source():
    """Register one intelligence source/feed."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        feed = threat_intel_hub.register_feed(
            str(data.get("name") or ""),
            str(data.get("source_uri") or data.get("url") or ""),
            str(data.get("license") or ""),
            str(data.get("trust_level") or "untrusted"),
            source_type=str(data.get("source_type") or ""),
            source_uri=str(data.get("source_uri") or data.get("url") or ""),
            license_url=str(data.get("license_url") or ""),
            notes=str(data.get("notes") or ""),
            enabled=bool(data.get("enabled", True)),
        )
        return jsonify(feed), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/sources/<int:feed_id>/enabled", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_source_enabled(feed_id: int):
    """Enable or disable one intelligence source."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        feed = threat_intel_hub.set_feed_active(
            feed_id, bool(data.get("enabled", True)), _principal(), str(data.get("reason") or "")
        )
        return jsonify(feed), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/sources/<int:feed_id>/sync", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_source_sync(feed_id: int):
    """Import an operator-supplied batch of documents into one source."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        documents = data.get("documents")
        if not isinstance(documents, list) or not documents:
            raise ValueError("documents are required")
        return jsonify(
            threat_intel_hub.sync_feed_documents(
                feed_id, [str(item) for item in documents], _principal(), str(data.get("format") or "auto")
            )
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/sources/<int:feed_id>/sync-runs", methods=["GET"])
@perm("read")
def sec_source_sync_runs(feed_id: int):
    """List sync runs for one intelligence source."""
    from modules.loop import threat_intel_hub

    limit = _int_arg("limit", 50, 1, 500)
    rows = [row for row in threat_intel_hub.sync_runs(limit=1000) if int(row.get("feed_id", 0) or 0) == int(feed_id)]
    return jsonify({"runs": rows[:limit]}), 200


@loop_security_v1_bp.route("/api/v1/security/imports", methods=["GET"])
@perm("read")
def sec_list_imports():
    """List quarantined rule/indicator imports."""
    from modules.loop import threat_intel_hub

    status = str(request.args.get("status", "") or "").strip()
    if status and status not in {"pending", "promoted", "rejected"}:
        return jsonify({"error": f"unknown status: {status}"}), 400
    rows = threat_intel_hub.list_imports(status=status, limit=_int_arg("limit", 100, 1, 1000))
    for row in rows:
        row["source_id"] = row.get("feed_id")
    return jsonify({"imports": rows}), 200


@loop_security_v1_bp.route("/api/v1/security/imports/<int:import_id>/promote", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_promote_import(import_id: int):
    """Promote a quarantined import into draft rules."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        result = threat_intel_hub.resolve_quarantine(
            import_id, True, _principal(), str(data.get("changelog") or data.get("reason") or "")
        )
        inner = result.get("result") if isinstance(result.get("result"), dict) else {}
        rules = inner.get("rules") if isinstance(inner.get("rules"), list) else []
        return jsonify(
            {"rule": rules[0] if rules else None, "version": 1, "result": result, "status": result.get("status")}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/imports/<int:import_id>/reject", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_reject_import(import_id: int):
    """Reject a quarantined import; reason is mandatory."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        reason = str(data.get("reason") or "").strip()
        if not reason:
            raise ValueError("a rejection reason is required")
        result = threat_intel_hub.resolve_quarantine(import_id, False, _principal(), reason)
        return jsonify({"rejected": import_id, "result": result}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/rules", methods=["GET"])
@perm("read")
def sec_list_rules():
    """List detection rules, optionally by status."""
    from modules.loop import threat_intel_hub

    status = str(request.args.get("status", "") or "").strip()
    allowed = {"", "draft", "quarantined", "validated", "approved", "active", "disabled", "revoked", "rejected"}
    if status not in allowed:
        return jsonify({"error": f"unknown status: {status}"}), 400
    rows = threat_intel_hub.list_rules(status if status not in {"disabled", "revoked"} else "")
    limit = _int_arg("limit", 200, 1, 1000)
    if status in {"disabled", "revoked"}:
        rows = []
    return jsonify({"rules": rows[:limit]}), 200


@loop_security_v1_bp.route("/api/v1/security/rules/import", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_import_rule():
    """Import rule content into draft/quarantine."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        content = str(data.get("content") or "")
        if not content.strip():
            raise ValueError("rule content is required")
        fmt = str(data.get("format") or "sigma").strip().lower()
        if fmt not in {"sigma", "yara", "suricata", "auto", "stix", "json"}:
            raise ValueError("format must be sigma, yara or suricata")
        result = threat_intel_hub.import_content(_requested_feed(data), content, fmt)
        return jsonify(result), (201 if int(result.get("imported", 0) or 0) > 0 else 200)
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/rules/<int:rule_id>", methods=["GET"])
@perm("read")
def sec_get_rule(rule_id: int):
    """Return one rule with immutable versions."""
    from modules.loop import threat_intel_hub

    rule = threat_intel_hub.get_rule(rule_id)
    if rule is None:
        return jsonify({"error": "detection rule not found"}), 404
    return jsonify({"rule": rule, "versions": rule.get("versions", [])}), 200


@loop_security_v1_bp.route("/api/v1/security/rules/<int:rule_id>/versions/<int:version>", methods=["GET"])
@perm("read")
def sec_rule_version(rule_id: int, version: int):
    """Return one immutable rule version."""
    from modules.loop import threat_intel_hub

    try:
        rows = threat_intel_hub.rule_versions(rule_id)
    except KeyError:
        return jsonify({"error": "detection rule not found"}), 404
    match = next((row for row in rows if int(row.get("version", 0) or 0) == int(version)), None)
    if match is None:
        return jsonify({"error": "rule version not found"}), 404
    return jsonify(match), 200


@loop_security_v1_bp.route("/api/v1/security/rules/<int:rule_id>/transition", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_transition_rule(rule_id: int):
    """Transition one rule through its lifecycle."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        rule = threat_intel_hub.transition_rule(
            rule_id, str(data.get("status") or ""), _principal(), str(data.get("reason") or "")
        )
        return jsonify(rule), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/rules/<int:rule_id>/rollback", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_rollback_rule(rule_id: int):
    """Roll one rule back to a previous active version."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        version = int(data.get("version") or 0)
        if version > 0:
            rows = threat_intel_hub.rule_versions(rule_id)
            match = next((row for row in rows if int(row.get("version", 0) or 0) == version), None)
            if match is None:
                return jsonify({"error": "rule version not found"}), 404
            revised = threat_intel_hub.revise_rule(
                rule_id, str(match.get("body") or ""), _principal(), f"rollback to version {version}"
            )
            rule = threat_intel_hub.transition_rule(rule_id, "active", _principal(), f"rollback to version {version}")
            return jsonify(rule or revised), 200
        return jsonify(threat_intel_hub.rollback_rule(rule_id, _principal(), str(data.get("reason") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/indicators", methods=["GET"])
@perm("read")
def sec_list_indicators():
    """List normalized indicators with an optional type filter."""
    from modules.loop import threat_intel_hub

    kind = str(request.args.get("type", "") or "").strip().lower()
    allowed = {"", "ipv4", "ipv6", "domain", "url", "hash", "sha256", "sha1", "md5"}
    if kind not in allowed:
        return jsonify({"error": f"unknown indicator type: {kind}"}), 400
    rows = threat_intel_hub.list_indicators()
    if kind:
        if kind == "hash":
            rows = [row for row in rows if str(row.get("indicator_type", "")) in {"sha256", "sha1", "md5"}]
        else:
            rows = [row for row in rows if str(row.get("indicator_type", "")) == kind]
    return jsonify({"indicators": rows[: _int_arg("limit", 200, 1, 1000)]}), 200


@loop_security_v1_bp.route("/api/v1/security/indicators/import", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_import_indicators():
    """Import indicator rows into normalized storage."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        items = data.get("indicators")
        if not isinstance(items, list) or not items:
            raise ValueError("no indicators supplied")
        result = threat_intel_hub.import_indicators(_requested_feed(data), items, _principal())
        return jsonify({"imported": int(result.get("imported", 0) or 0), "result": result}), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/stix/import", methods=["POST"])
@csrf_guard
@perm("manage_intel")
def sec_import_stix():
    """Import a STIX bundle."""
    from modules.loop import threat_intel_hub

    data = _body()
    try:
        content = str(data.get("content") or "")
        if not content.strip():
            raise ValueError("STIX content is required")
        return jsonify(threat_intel_hub.import_stix(_requested_feed(data), content, _principal())), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/stix/objects", methods=["GET"])
@perm("read")
def sec_list_stix_objects():
    """List stored STIX objects."""
    from modules.loop import threat_intel_hub

    status = str(request.args.get("status", "") or "").strip()
    if status and status not in {"quarantined", "accepted", "rejected", "imported"}:
        return jsonify({"error": f"unknown status: {status}"}), 400
    wanted = "imported" if status == "accepted" else status
    rows = threat_intel_hub.list_stix_objects(status=wanted, limit=_int_arg("limit", 100, 1, 1000))
    for row in rows:
        if row.get("status") == "imported":
            row["status"] = "accepted"
    return jsonify({"objects": rows}), 200


# --------------------------------------------------------------------------
# RBAC users
# --------------------------------------------------------------------------


@loop_security_v1_bp.route("/api/v1/security/users", methods=["GET"])
@perm("manage_accounts")
def sec_list_users():
    """List named accounts with metadata only."""
    from modules.loop import rbac

    return jsonify({"users": rbac.list_users(), "roles": list(rbac.ROLES), "builtin": ""}), 200


@loop_security_v1_bp.route("/api/v1/security/users", methods=["POST"])
@csrf_guard
@perm("manage_accounts")
def sec_create_user():
    """Create one named account with an initial password and role."""
    from modules.loop import rbac

    data = _body()
    try:
        account = rbac.create_user(
            str(data.get("username") or data.get("name") or ""),
            str(data.get("password") or ""),
            str(data.get("role") or "viewer"),
        )
        return jsonify(account), 201
    except Exception as exc:
        if isinstance(exc, ValueError) and "already exists" in str(exc):
            detail = str(exc)
            return jsonify({"error": detail}), 409
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/users/<ref>", methods=["PATCH"])
@csrf_guard
@perm("manage_accounts")
def sec_update_user(ref: str):
    """Update role/enabled on one account."""
    from modules.loop import rbac

    data = _body()
    try:
        current = rbac.resolve_user(ref)
        role = data.get("role") if "role" in data else None
        active = data.get("enabled") if "enabled" in data else data.get("active")
        account = rbac.update_user(str(current["name"]), role=role, active=None if active is None else bool(active))
        rbac._audit(_principal(), "account_update_by", str(current["name"]), str(account.get("role", "")))
        return jsonify(account), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/users/<ref>/password", methods=["POST"])
@csrf_guard
@perm("manage_accounts")
def sec_reset_user_password(ref: str):
    """Reset one account password."""
    from modules.loop import rbac

    data = _body()
    try:
        current = rbac.resolve_user(ref)
        rbac.set_password(str(current["name"]), str(data.get("password") or ""), _principal())
        return jsonify({"ok": True, "username": current["name"], "password_set": True}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/users/<ref>", methods=["DELETE"])
@csrf_guard
@perm("manage_accounts")
def sec_delete_user(ref: str):
    """Delete one named account."""
    from modules.loop import rbac

    try:
        current = rbac.resolve_user(ref)
        removed = rbac.delete_account(str(current["name"]), _principal())
        return jsonify({"deleted": int(current.get("id", 0) or 0), "removed": removed}), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Runtime policy / decisions / emergency stop
# --------------------------------------------------------------------------


@loop_security_v1_bp.route("/api/v1/security/policy", methods=["GET"])
@perm("read")
def sec_get_policy():
    """Return runtime policy."""
    from modules.loop import runtime_risk

    return jsonify(runtime_risk.policy()), 200


@loop_security_v1_bp.route("/api/v1/security/policy", methods=["PUT"])
@csrf_guard
@perm("manage_policy")
def sec_set_policy():
    """Update runtime policy without flipping emergency stop."""
    from modules.loop import runtime_risk

    try:
        return jsonify(runtime_risk.set_policy(_body(), _principal(), str(_body().get("reason") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/emergency-stop", methods=["POST"])
@csrf_guard
@perm("emergency_stop")
def sec_emergency_stop():
    """Engage or release the loop-wide emergency stop."""
    from modules.loop import runtime_risk

    data = _body()
    stop = bool(data.get("stop", True))
    try:
        if stop:
            result = runtime_risk.engage_emergency_stop(_principal(), str(data.get("reason") or ""))
            return jsonify(
                {
                    "emergency_stop": True,
                    "paused_tasks": len(result.get("paused", [])),
                    "session_epoch": result.get("epoch"),
                }
            ), 200
        runtime_risk.release_emergency_stop(_principal(), str(data.get("reason") or ""))
        return jsonify({"emergency_stop": False, "paused_tasks": 0, "session_epoch": runtime_risk.session_epoch()}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/decisions", methods=["GET"])
@perm("read")
def sec_decisions():
    """List runtime policy decisions."""
    from modules.loop import runtime_risk

    return jsonify(
        {
            "decisions": runtime_risk.decisions(
                limit=_int_arg("limit", 100, 1, 1000),
                policy_name=str(request.args.get("policy", "") or ""),
                action=str(request.args.get("action", "") or ""),
            )
        }
    ), 200


@loop_security_v1_bp.route("/api/v1/security/decisions/summary", methods=["GET"])
@perm("read")
def sec_decisions_summary():
    """Return policy decision counters."""
    from modules.loop import runtime_risk

    return jsonify(runtime_risk.decision_summary()), 200


# --------------------------------------------------------------------------
# Audit events
# --------------------------------------------------------------------------


def _event_rows(task_id: str, limit: int) -> list[dict[str, Any]]:
    from modules import loop_audit

    task_ids = [task_id] if task_id else []
    if not task_ids:
        try:
            from modules import lazy_loop

            task_ids = [str(row.get("task_id", "") or "") for row in lazy_loop.TaskStore().list() if row.get("task_id")]
        except Exception:
            task_ids = []
    rows: list[dict[str, Any]] = []
    for current in task_ids:
        for index, row in enumerate(loop_audit.events(current, limit=limit)):
            item = dict(row)
            item["task_id"] = item.get("task_id") or current
            item["event_type"] = item.get("event_type") or item.get("kind") or "audit"
            item["severity"] = item.get("severity") or "info"
            item["occurred_at"] = item.get("occurred_at") or item.get("ts") or 0.0
            item["attributes"] = item.get("attributes") or row
            item["id"] = item.get("id") or f"{current}:{index}"
            rows.append(item)
    rows.sort(key=lambda item: float(item.get("occurred_at", 0.0) or 0.0))
    return rows[-max(1, int(limit or 200)) :]


@loop_security_v1_bp.route("/api/v1/security/events", methods=["GET"])
@perm("audit_export")
def sec_events():
    """List hash-chained audit events across one task or all tasks."""
    try:
        task = str(request.args.get("task", "") or "").strip()
        rows = _event_rows(task, _int_arg("limit", 200, 1, 5000))
        event_type = str(request.args.get("type", "") or "").strip()
        trace = str(request.args.get("trace", "") or "").strip()
        if event_type:
            rows = [row for row in rows if str(row.get("event_type", "") or row.get("kind", "")) == event_type]
        if trace:
            rows = [row for row in rows if str(row.get("trace_id", "") or row.get("trace", "")) == trace]
        return jsonify({"events": rows}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/tasks/<task_id>/timeline", methods=["GET"])
@perm("audit_export")
def sec_task_timeline(task_id: str):
    """Return merged timeline rows for one task."""
    from modules import loop_audit

    try:
        return jsonify(
            {"task_id": task_id, "events": loop_audit.timeline(task_id)[-_int_arg("limit", 500, 1, 2000) :]}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/events/verify", methods=["GET"])
@perm("audit_export")
def sec_events_verify():
    """Verify one task chain or aggregate all task chains."""
    from modules import loop_audit

    try:
        task = str(request.args.get("task", "") or "").strip()
        if task:
            result = loop_audit.verify_task(task)
            result.setdefault("ok", bool(result.get("valid", result.get("ok", False))))
            return jsonify(result), 200
        health = loop_audit.health()
        return jsonify({"ok": int(health.get("broken", 0) or 0) == 0, "health": health}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/events/export", methods=["GET"])
@perm("audit_export")
def sec_events_export():
    """Export filtered audit events as JSONL or CSV."""
    try:
        fmt = str(request.args.get("format", "jsonl") or "jsonl").strip().lower()
        if fmt not in {"jsonl", "csv"}:
            return jsonify({"error": "format must be jsonl or csv"}), 400
        task = str(request.args.get("task", "") or "").strip()
        rows = _event_rows(task, _int_arg("limit", 1000, 1, 5000))
        filename = f"lazyown-audit-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.{fmt}"
        if fmt == "jsonl":
            body = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + ("\n" if rows else "")
            return Response(
                body,
                mimetype="application/x-ndjson",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["id", "task_id", "event_type", "severity", "occurred_at", "attributes"])
        for row in rows:
            writer.writerow(
                [
                    row.get("id", ""),
                    row.get("task_id", ""),
                    row.get("event_type", ""),
                    row.get("severity", ""),
                    row.get("occurred_at", ""),
                    json.dumps(row.get("attributes", {}), ensure_ascii=False),
                ]
            )
        return Response(
            stream.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/events/health", methods=["GET"])
@perm("read")
def sec_events_health():
    """Return audit health counters."""
    from modules import loop_audit

    health = loop_audit.health()
    return jsonify({"enabled": bool(health.get("enabled", True)), "stats": health, **health}), 200


# --------------------------------------------------------------------------
# Safety lab
# --------------------------------------------------------------------------


@loop_security_v1_bp.route("/api/v1/security/lab/scenarios", methods=["GET"])
@perm("read")
def sec_lab_scenarios():
    """List seeded and custom lab scenarios."""
    from modules.loop import safety_lab

    return jsonify({"scenarios": safety_lab.list_scenarios()}), 200


@loop_security_v1_bp.route("/api/v1/security/lab/scenarios", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_lab_scenario_create():
    """Create one versioned lab scenario."""
    from modules.loop import safety_lab

    try:
        return jsonify(safety_lab.create_scenario(_body())), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/lab/scenarios/<int:scenario_id>/enabled", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_lab_scenario_enabled(scenario_id: int):
    """Enable or disable one lab scenario."""
    from modules.loop import safety_lab

    try:
        return jsonify(safety_lab.set_scenario_enabled(scenario_id, bool(_body().get("enabled", True)))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/lab/scenarios/<int:scenario_id>/run", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_lab_scenario_run(scenario_id: int):
    """Run one lab scenario and record its verdict."""
    from modules.loop import safety_lab

    try:
        return jsonify(safety_lab.run_scenario_by_id(scenario_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/lab/run-all", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_lab_run_all():
    """Run every enabled lab scenario."""
    from modules.loop import safety_lab

    try:
        return jsonify(safety_lab.run_all_scenarios()), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/lab/runs", methods=["GET"])
@perm("read")
def sec_lab_runs():
    """List recorded lab runs."""
    from modules.loop import safety_lab

    scenario = _int_arg("scenario", 0, 0, 10**9)
    return jsonify({"runs": safety_lab.list_runs(scenario, _int_arg("limit", 100, 1, 1000))}), 200


@loop_security_v1_bp.route("/api/v1/security/lab/summary", methods=["GET"])
@perm("read")
def sec_lab_summary():
    """Return lab pass/fail summary."""
    from modules.loop import safety_lab

    return jsonify(safety_lab.summary()), 200


# --------------------------------------------------------------------------
# Detection validation
# --------------------------------------------------------------------------


@loop_security_v1_bp.route("/api/v1/security/validation/plans", methods=["GET"])
@perm("read")
def sec_validation_plans():
    """List detection validation plans."""
    from modules.loop import detection_validation as dv

    status = str(request.args.get("status", "") or "").strip()
    return jsonify({"plans": dv.list_plans(status)}), 200


@loop_security_v1_bp.route("/api/v1/security/validation/plans", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_validation_create():
    """Create a validation plan with optional cases."""
    from modules.loop import detection_validation as dv

    data = _body()
    try:
        plan = dv.create_plan(
            str(data.get("owner") or _principal()),
            str(data.get("name") or ""),
            _time_value(data.get("window_start")),
            _time_value(data.get("window_end")),
            data.get("asset_scope", data.get("scope", [])),
            data.get("stop_conditions", []),
            str(data.get("detector") or ""),
            cases=data.get("cases") if isinstance(data.get("cases"), list) else None,
        )
        return jsonify(plan), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/plans/<int:plan_id>/cases", methods=["GET"])
@perm("read")
def sec_validation_cases(plan_id: int):
    """List cases for one validation plan."""
    from modules.loop import detection_validation as dv

    try:
        if dv.get_plan(plan_id) is None:
            raise KeyError(f"unknown plan: {plan_id}")
        return jsonify({"cases": dv.list_cases(plan_id)}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/plans/<int:plan_id>/cases", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_validation_add_case(plan_id: int):
    """Add one case to a validation plan."""
    from modules.loop import detection_validation as dv

    data = _body()
    try:
        case = dv.add_case(
            plan_id,
            str(data.get("name") or ""),
            str(data.get("technique") or ""),
            bool(data.get("expected_alert", True)),
        )
        return jsonify(case), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/plans/<int:plan_id>/approve", methods=["POST"])
@csrf_guard
@perm("approve")
def sec_validation_approve(plan_id: int):
    """Approve one validation plan."""
    from modules.loop import detection_validation as dv

    try:
        plan = dv.approve_plan(plan_id, _principal(), str(_body().get("reason") or ""))
        return jsonify(plan), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/plans/<int:plan_id>/run", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_validation_run(plan_id: int):
    """Start a validation run for an approved plan."""
    from modules.loop import detection_validation as dv

    try:
        return jsonify(dv.start_run(plan_id, _principal())), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/plans/<int:plan_id>/runs", methods=["GET"])
@perm("read")
def sec_validation_plan_runs(plan_id: int):
    """List runs for one validation plan."""
    from modules.loop import detection_validation as dv

    return jsonify({"runs": dv.list_runs(plan_id, _int_arg("limit", 50, 1, 500))}), 200


@loop_security_v1_bp.route("/api/v1/security/validation/runs/<int:run_id>/results", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_validation_import_results(run_id: int):
    """Import structured run results."""
    from modules.loop import detection_validation as dv

    data = _body()
    try:
        results = data.get("results")
        if not isinstance(results, list) or not results:
            raise ValueError("no results supplied")
        return jsonify(dv.import_run_results(run_id, results, str(data.get("notes") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/runs/<int:run_id>/import", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_validation_import_export(run_id: int):
    """Import a connector export (csv/jsonl/syslog) into one run."""
    from modules.loop import detection_validation as dv

    data = _body()
    try:
        result = dv.import_run_export(
            run_id, str(data.get("content") or ""), str(data.get("format") or "jsonl"), str(data.get("notes") or "")
        )
        return jsonify(
            {"run": result, "accepted": result.get("accepted", 0), "rejected": result.get("rejected", [])}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/runs/<int:run_id>/cancel", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_validation_cancel(run_id: int):
    """Cancel a running validation run; reason is mandatory."""
    from modules.loop import detection_validation as dv

    data = _body()
    try:
        reason = str(data.get("reason") or "").strip()
        if not reason:
            raise ValueError("a cancellation reason is required")
        return jsonify(dv.cancel_run(run_id, reason)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/validation/runs/<int:run_id>/report", methods=["GET"])
@perm("read")
def sec_validation_run_report(run_id: int):
    """Return the validation report scoped to one run."""
    from modules.loop import detection_validation as dv

    try:
        return jsonify(dv.report_for_run(run_id)), 200
    except Exception as exc:
        return _error(exc)


# --------------------------------------------------------------------------
# Security evolution / signed releases
# --------------------------------------------------------------------------


@loop_security_v1_bp.route("/api/v1/security/findings", methods=["GET"])
@perm("read")
def sec_list_findings():
    """List evolution findings, optionally by status."""
    from modules.loop import security_evolution

    try:
        status = str(request.args.get("status", "") or "").strip()
        return jsonify(
            {"findings": security_evolution.list_findings(limit=_int_arg("limit", 200, 1, 1000), status=status)}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/findings", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_create_finding():
    """Create one evolution finding."""
    from modules.loop import security_evolution

    data = _body()
    try:
        detail = str(data.get("detail") or data.get("title") or "")
        if not detail.strip():
            raise ValueError("finding title or detail is required")
        finding = security_evolution.record_finding(
            str(data.get("kind") or data.get("source_type") or "other"),
            detail,
            str(data.get("source") or data.get("source_type") or "manual"),
            title=str(data.get("title") or detail[:120]),
            severity=str(data.get("severity") or "medium"),
            confidence=float(data.get("confidence", 0.5) if data.get("confidence") is not None else 0.5),
            status=str(data.get("status") or "open"),
            source_type=str(data.get("source_type") or "manual"),
            source_ref=str(data.get("source_ref") or ""),
            dedupe_key=str(data.get("dedupe_key") or ""),
            evidence=data.get("evidence"),
        )
        return jsonify(finding), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/findings/from-validation/<int:run_id>", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_findings_from_validation(run_id: int):
    """Turn validation misses/false positives into evolution findings."""
    from modules.loop import security_evolution

    try:
        findings = security_evolution.findings_from_validation(run_id)
        return jsonify({"findings": findings, "created": len(findings)}), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/proposals", methods=["GET"])
@perm("read")
def sec_list_proposals():
    """List evolution proposals."""
    from modules.loop import security_evolution

    try:
        status = str(request.args.get("status", "") or "").strip()
        return jsonify(
            {"proposals": security_evolution.list_proposals(limit=_int_arg("limit", 200, 1, 1000), status=status)}
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/proposals", methods=["POST"])
@csrf_guard
@perm("run_task")
def sec_create_proposal():
    """Create one evolution proposal."""
    from modules.loop import security_evolution

    data = _body()
    try:
        finding_ids = data.get("finding_ids")
        if not isinstance(finding_ids, list):
            finding_ids = [data.get("finding_id")] if data.get("finding_id") else []
        proposal = security_evolution.create_proposal(
            _principal(),
            str(data.get("title") or data.get("problem") or ""),
            [int(item) for item in finding_ids if item is not None],
            str(data.get("test_plan") or ""),
            str(data.get("rollback_plan") or ""),
            payload=data,
            root_cause=str(data.get("root_cause") or ""),
            change_summary=str(data.get("change_summary") or ""),
            risk_level=str(data.get("risk_level") or "medium"),
        )
        return jsonify(proposal), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/proposals/<int:proposal_id>/approve", methods=["POST"])
@csrf_guard
@perm("approve")
def sec_approve_proposal(proposal_id: int):
    """Approve one proposal."""
    from modules.loop import security_evolution

    try:
        return jsonify(
            security_evolution.approve_proposal(proposal_id, _principal(), str(_body().get("reason") or ""))
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/proposals/<int:proposal_id>/reject", methods=["POST"])
@csrf_guard
@perm("approve")
def sec_reject_proposal(proposal_id: int):
    """Reject one proposal."""
    from modules.loop import security_evolution

    try:
        return jsonify(
            security_evolution.reject_proposal(proposal_id, _principal(), str(_body().get("reason") or ""))
        ), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/proposals/<int:proposal_id>/gate", methods=["POST"])
@csrf_guard
@perm("approve")
def sec_run_gate(proposal_id: int):
    """Run the regression gate for one proposal."""
    from modules.loop import security_evolution

    data = _body()
    try:
        plan_id = int(data.get("validation_plan_id") or 0) or None
        return jsonify(security_evolution.regression_gate(proposal_id, validation_plan_id=plan_id)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/proposals/<int:proposal_id>/gate", methods=["GET"])
@perm("read")
def sec_get_gate(proposal_id: int):
    """Return the last persisted regression gate report."""
    from modules.loop import security_evolution

    try:
        security_evolution.get_proposal(proposal_id)
    except Exception as exc:
        return _error(exc)
    gate = security_evolution.last_regression_gate(proposal_id)
    if gate is None:
        return jsonify({"error": "no regression gate recorded"}), 404
    return jsonify(gate), 200


@loop_security_v1_bp.route("/api/v1/security/releases", methods=["GET"])
@perm("read")
def sec_list_releases():
    """List signed evolution releases."""
    from modules.loop import security_evolution

    return jsonify({"releases": security_evolution.list_releases(limit=_int_arg("limit", 200, 1, 1000))}), 200


@loop_security_v1_bp.route("/api/v1/security/releases", methods=["POST"])
@csrf_guard
@perm("manage_releases")
def sec_create_release():
    """Create a signed release from an approved proposal."""
    from modules.loop import security_evolution

    data = _body()
    try:
        proposal_id = int(data.get("proposal_id") or 0)
        if proposal_id <= 0:
            raise ValueError("proposal_id is required")
        version = str(data.get("version") or "").strip()
        if not version:
            base = security_evolution._base_version()
            version = str(int(base) + 1) if str(base).isdigit() else f"v{int(time.time())}"
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        result = security_evolution.create_release(
            proposal_id,
            version,
            _principal(),
            payload,
            validation_plan_id=int(data["validation_plan_id"]) if data.get("validation_plan_id") else None,
        )
        return jsonify(result), 201
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/release-key", methods=["GET"])
@perm("read")
def sec_release_key():
    """Return current/next signing keys and rotations."""
    from modules.loop import security_evolution

    try:
        return jsonify(security_evolution.release_key_status()), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/release-key/rotate", methods=["POST"])
@csrf_guard
@perm("manage_releases")
def sec_rotate_release_key():
    """Promote the successor signing key."""
    from modules.loop import security_evolution

    try:
        return jsonify(security_evolution.rotate_key(_principal(), reason=str(_body().get("reason") or ""))), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/releases/<ref>/rollback", methods=["POST"])
@csrf_guard
@perm("manage_releases")
def sec_rollback_release(ref: str):
    """Activate a previous release version."""
    from modules.loop import security_evolution

    try:
        result = security_evolution.rollback_release(ref, _principal(), str(_body().get("reason") or ""))
        return jsonify({"rolled_back": result.get("active"), "current": result.get("active"), **result}), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/releases/<ref>/verify", methods=["GET"])
@perm("read")
def sec_verify_release(ref: str):
    """Verify one release package signature and hash."""
    from modules.loop import security_evolution

    try:
        return jsonify(security_evolution.verify_release(ref)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/releases/<ref>/diff", methods=["GET"])
@perm("read")
def sec_release_diff(ref: str):
    """Diff one release against another version."""
    from modules.loop import security_evolution

    try:
        other = str(
            request.args.get("other") or request.args.get("against") or request.args.get("version") or ""
        ).strip()
        if not other:
            raise ValueError("other version is required")
        return jsonify(security_evolution.version_diff(other, ref)), 200
    except Exception as exc:
        return _error(exc)


@loop_security_v1_bp.route("/api/v1/security/releases/<ref>/package", methods=["GET"])
@perm("read")
def sec_release_package(ref: str):
    """Download one signed release package JSON."""
    from modules.loop import security_evolution

    try:
        package = security_evolution.release_package(ref)
        version = str(package.get("version", ref))
        return Response(
            json.dumps(package, ensure_ascii=False, sort_keys=True),
            mimetype="application/json",
            headers={"Content-Disposition": f'attachment; filename="lazyown-release-v{version}.json"'},
        )
    except Exception as exc:
        return _error(exc)


__all__ = ["loop_security_v1_bp"]
