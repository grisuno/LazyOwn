"""Beacon inspection API blueprint for the C2 server.

Serves the per-implant command history and the implant context menu the
viz.js beacon view renders. Runtime state (beacon results, the beacon
store, the BlackSand client registry and the record reader) is injected
through the Flask app config by the host application, so the blueprint
never imports ``lazyc2`` itself.
"""

from __future__ import annotations

from pathlib import Path

from flask import Blueprint, current_app, jsonify

from lazyc2.security.auth import requires_auth

beacons_bp = Blueprint("beacons", __name__)

_BEACON_REPO_ROOT = Path(__file__).resolve().parents[2]
_BEACON_SESSIONS_DIR = _BEACON_REPO_ROOT / "sessions"


def _results() -> dict:
    """Return the live in-memory beacon result map."""
    return current_app.config.get("LAZYOWN_BEACON_RESULTS", {})


def _bsb_clients() -> set[str]:
    """Return the live BlackSand beacon client registry."""
    return current_app.config.get("LAZYOWN_BSB_BEACON_CLIENTS", set())


def _read_records(client_id: str) -> list[dict]:
    """Read one beacon's ordered history through the injected reader."""
    reader = current_app.config.get("LAZYOWN_BEACON_READ_RECORDS")
    return reader(client_id) if callable(reader) else []


def _safe_client_id(client_id: str) -> str | None:
    """Return the sanitized client id, or ``None`` when it is invalid."""
    safe_id = "".join(c for c in str(client_id) if c.isalnum() or c in "-_")
    if not safe_id or safe_id != str(client_id):
        return None
    return safe_id


def _detect_beacon_type(safe_id: str, platform: str) -> tuple[str, str]:
    """Classify one connected implant by its runtime family.

    Delegates to ``modules.beacon_kinds.detect_beacon_type``.

    Args:
        safe_id: Sanitized beacon client id.
        platform: Platform string reported by the beacon ("windows"/"linux").

    Returns:
        Tuple ``(type, label)``.
    """
    from modules.beacon_kinds import detect_beacon_type

    return detect_beacon_type(safe_id, platform, _bsb_clients(), _BEACON_SESSIONS_DIR)


def _beacon_capabilities(beacon_type: str) -> dict:
    """Return the capability flags for one beacon family.

    Args:
        beacon_type: Family from :func:`_detect_beacon_type`.

    Returns:
        Capability flag dict.
    """
    from modules.beacon_kinds import beacon_capabilities

    return beacon_capabilities(beacon_type)


def _beacon_menu_bofs(capabilities: dict) -> list[dict]:
    """List catalog BOFs compatible with one beacon platform.

    Args:
        capabilities: Flags from :func:`_beacon_capabilities`.

    Returns:
        List of BOF summary dicts.
    """
    from modules.beacon_kinds import beacon_menu_bofs

    return beacon_menu_bofs(capabilities, _BEACON_SESSIONS_DIR)


def _beacon_menu_playbooks() -> list[dict]:
    """List the APT adversarial playbooks available for chains.

    Returns:
        List of playbook summary dicts.
    """
    from modules.beacon_kinds import beacon_menu_playbooks

    return beacon_menu_playbooks(_BEACON_REPO_ROOT)


@beacons_bp.route("/api/beacon_results/<client_id>", methods=["GET"])
@requires_auth
def api_beacon_results(client_id):
    """Return the full ordered command/result history for one beacon.

    Falls back to the in-memory latest result when the on-disk JSONL
    history is missing so GUI2 always has something to render.

    Args:
        client_id: Beacon id from the URL.

    Returns:
        JSON with ``client_id`` and ``records``, or a 400 on a bad id.
    """
    safe_id = _safe_client_id(client_id)
    if safe_id is None:
        return jsonify({"error": "Invalid client_id"}), 400
    records = _read_records(safe_id)
    results = _results()
    if not records and safe_id in results:
        records = [results[safe_id]]
    return jsonify({"client_id": safe_id, "records": records}), 200


@beacons_bp.route("/api/beacon_menu/<client_id>", methods=["GET"])
@requires_auth
def api_beacon_menu(client_id):
    """Return the implant context-menu payload for one beacon.

    Combines the detected beacon family (BlackSandBeacon, LazyOwn Go
    agent or Windows C beacon) with its capabilities, the compatible
    BOF catalog slice, the APT adversarial playbooks and the capability
    command catalog so the viz.js implant menu can render everything
    without a second round trip.

    Args:
        client_id: Beacon id from the URL.

    Returns:
        JSON menu payload, or a 400 on a bad id.
    """
    safe_id = _safe_client_id(client_id)
    if safe_id is None:
        return jsonify({"error": "Invalid client_id"}), 400
    from modules.beacon_kinds import beacon_commands

    record = _results().get(safe_id) or {}
    platform = str(record.get("client", "") or "").strip().lower()
    beacon_type, type_label = _detect_beacon_type(safe_id, platform)
    capabilities = _beacon_capabilities(beacon_type)
    ips = str(record.get("ips", "") or "").split(",")[0].strip().strip("[]'\"")
    return (
        jsonify(
            {
                "client_id": safe_id,
                "ip": ips if ips != "-" else "",
                "platform": platform,
                "beacon_type": beacon_type,
                "type_label": type_label,
                "capabilities": capabilities,
                "bofs": _beacon_menu_bofs(capabilities),
                "playbooks": _beacon_menu_playbooks(),
                "beacon_commands": beacon_commands(beacon_type),
            }
        ),
        200,
    )


def init_beacons_bp(app, limiter=None, limit: str = "120 per minute") -> None:
    """Apply the host rate limit to the mounted beacon routes.

    Flask defers blueprint views until registration, so the limit is
    applied to ``app.view_functions`` right after mounting. The limiter
    stays optional and re-initialisation is idempotent.

    Args:
        app: The Flask application that already mounted ``beacons_bp``.
        limiter: The application rate limiter, if any.
        limit: Limit string for both beacon inspection endpoints.
    """
    if limiter is None or app is None or not limit:
        return
    applied = app.extensions.setdefault("lazyown_limited_endpoints", set())
    for name in ("api_beacon_results", "api_beacon_menu"):
        endpoint = f"beacons.{name}"
        view = app.view_functions.get(endpoint)
        if view is None or endpoint in applied:
            continue
        app.view_functions[endpoint] = limiter.limit(limit)(view)
        applied.add(endpoint)


__all__ = ["beacons_bp", "init_beacons_bp"]
