"""Prompt-pack blueprint — reversible memory-file packs over HTTP.

Delegates to :mod:`modules.lazy_promptpacks`, the same implementation the
``lazypack`` CLI uses. Every mutating route only accepts targets from
``orchestrator.prompt_packs.targets``: the web surface can never write to
an arbitrary path, even with a valid operator session.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from flask import Blueprint, jsonify, request

from lazyc2.blueprints.session_auth import require_operator_session
from lazyc2.extensions.decoy import decoy_response
from lazyc2.security.csrf_flow import csrf_guard

promptpacks_bp = Blueprint("promptpacks", __name__)

logger = logging.getLogger(__name__)

require_operator_session(promptpacks_bp)


def _config() -> dict:
    """Return the resolved prompt-pack settings."""
    from modules.orchestrator_config import prompt_packs_config

    return prompt_packs_config()


def _manager():
    """Return the shared prompt-pack manager."""
    from modules.lazy_promptpacks import default_manager

    return default_manager()


def _allowed_target(raw: str) -> Path | None:
    """Return the allowlisted target matching ``raw``.

    The returned path is always the operator-configured allowlist entry,
    never a path built from the request: user input is only compared as a
    normalized string and never resolved against the filesystem.
    """
    if not raw or "\x00" in raw:
        return None
    candidate = os.path.normcase(os.path.normpath(os.path.expanduser(raw)))
    for configured in _config().get("targets") or []:
        allowed = Path(str(configured)).expanduser().resolve()
        if os.path.normcase(os.path.normpath(str(allowed))) == candidate:
            return allowed
    return None


@promptpacks_bp.route("/api/promptpacks")
def promptpacks_status():
    """Return the state summary of every configured target."""
    decoy = decoy_response()
    if decoy:
        return decoy
    targets = [Path(t) for t in (_config().get("targets") or [])]
    return jsonify({"enabled": bool(_config().get("enabled")), "targets": _manager().status(targets)})


@promptpacks_bp.route("/api/promptpacks/apply", methods=["POST"])
@csrf_guard
def promptpacks_apply():
    """Apply one pack block to an allowlisted target."""
    decoy = decoy_response()
    if decoy:
        return decoy
    if not _config().get("enabled"):
        return jsonify({"error": "prompt_packs disabled in orchestrator"}), 403
    data = request.get_json(silent=True) or {}
    target = _allowed_target(str(data.get("target", "")))
    if target is None:
        return jsonify({"error": "target not in orchestrator.prompt_packs.targets"}), 403
    name = str(data.get("name", "") or "")
    content = str(data.get("content", "") or "")
    if not name or not content:
        return jsonify({"error": "name and content are required"}), 400
    try:
        return jsonify(_manager().apply(target, name, content))
    except ValueError:
        logger.exception("prompt pack apply failed for %s/%s", target, name)
        return jsonify({"error": "pack apply failed"}), 400


@promptpacks_bp.route("/api/promptpacks/remove", methods=["POST"])
@csrf_guard
def promptpacks_remove():
    """Strip one pack block from an allowlisted target."""
    decoy = decoy_response()
    if decoy:
        return decoy
    data = request.get_json(silent=True) or {}
    target = _allowed_target(str(data.get("target", "")))
    if target is None:
        return jsonify({"error": "target not in orchestrator.prompt_packs.targets"}), 403
    return jsonify({"removed": _manager().remove(target, str(data.get("name", "") or ""))})


@promptpacks_bp.route("/api/promptpacks/restore", methods=["POST"])
@csrf_guard
def promptpacks_restore():
    """Restore an allowlisted target from its exact-byte backup."""
    decoy = decoy_response()
    if decoy:
        return decoy
    data = request.get_json(silent=True) or {}
    target = _allowed_target(str(data.get("target", "")))
    if target is None:
        return jsonify({"error": "target not in orchestrator.prompt_packs.targets"}), 403
    return jsonify(_manager().restore(target))


__all__ = ["promptpacks_bp"]
