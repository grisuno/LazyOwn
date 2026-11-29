"""Decoy / honeypot page for unauthenticated visitors.

When a request comes from an IP that is not the operator's lhost the
C2 renders a decoy HTML page instead of the real interface. This module
is the single decoy contract: the monolith and every blueprint resolve
through :func:`decoy_response`, so mode precedence lives in exactly one
place (see :func:`modules.orchestrator_config.decoy_config`). Every
served decoy escalates through :mod:`modules.deception_alerts` as a
possible live intrusion (a scanner never belongs on the C2 surface).
"""

from __future__ import annotations

import logging

from flask import Response, abort, current_app, render_template, request


def decoy_response() -> str | None:
    """Serve a decoy page to non-operator IPs when decoy mode is enabled.

    Mode precedence (see :func:`modules.orchestrator_config.decoy_config`):
    module fallback ``page`` < YAML profile ``decoy.mode`` < payload
    ``orchestrator.decoy.mode`` < legacy payload ``c2_decoy_mode``.

    - ``"off"``: disabled; every request proceeds to normal handling.
    - ``"page"``: requests from IPs outside the operator allowlist
      receive a fake decoy page. This preserves the legacy honeypot look.
    - ``"deny"``: requests from non-operator IPs receive HTTP 403 instead
      of a misleading page. Use this when the decoy is not wanted.
    - ``"maze"``: requests from non-operator IPs receive the tarpit
      maze (:mod:`modules.tarpit_maze`) — an endless fake intranet that
      burns crawler time and context window while every step alerts.

    The operator allowlist is ``lhost``, ``127.0.0.1`` and the entries of
    the resolved ``operator_allowlist``.

    Returns:
        ``None`` when the request may proceed, otherwise the rendered
        decoy template (page mode), the maze page (maze mode) or a 403
        abort (deny mode).
    """
    try:
        from modules.orchestrator_config import decoy_config

        resolved = decoy_config()
    except Exception:
        return None
    mode = str(resolved.get("mode", "page") or "page").strip().lower()
    if mode == "off":
        return None
    client_ip = request.remote_addr
    lhost = current_app.config.get("lhost", "127.0.0.1")
    allowed_ips = {str(lhost), "127.0.0.1"}
    allowed_ips.update(
        ip.strip()
        for ip in str(resolved.get("operator_allowlist", "127.0.0.1") or "127.0.0.1")
        .replace("{lhost}", str(lhost))
        .split(",")
        if ip.strip()
    )
    if client_ip not in allowed_ips:
        logging.warning(
            "[decoy] Request from non-operator IP %s served decoy (%s mode)",
            client_ip,
            mode,
        )
        _alert_trigger(mode, str(request.path), client_ip)
        if mode == "deny":
            abort(403, description="Access denied")
        if mode == "maze":
            return _maze_response()
        return render_template("decoy.html")
    return None


def _alert_trigger(mode: str, path: str, client_ip: str) -> None:
    """Escalate one decoy serve through the deception backbone.

    The alert source stays stable (mode only, never the request path)
    so the per-(layer, source, peer) cooldown can collapse a crawling
    burst into one row instead of one row per unique path.

    Args:
        mode: Active decoy mode.
        path: Requested path (goes into the detail, not the source).
        client_ip: Non-operator peer IP.
    """
    try:
        from modules.deception_alerts import emit_alert

        emit_alert(
            "decoy",
            f"c2 {mode}",
            peer=client_ip,
            detail=f"non-operator IP reached the C2 surface at {path}",
            severity="high",
        )
    except Exception as exc:
        logging.getLogger("lazyc2.extensions.decoy").warning("decoy alert escalation failed: %s", exc)


def _maze_response() -> str:
    """Render one tarpit maze page for the Flask decoy surface.

    Returns:
        The maze HTML for the requested path (every page links deeper
        into the maze; the portal root is the entry point).
    """
    from modules.tarpit_maze import MAZE_ROOT, is_maze_path, page_html

    path = str(request.path or "/")
    if not is_maze_path(path):
        path = MAZE_ROOT
    html = page_html(path, links_per_page=8)
    return Response(html, status=200, mimetype="text/html")
