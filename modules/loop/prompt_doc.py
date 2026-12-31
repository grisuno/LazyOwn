"""Load the editable auto-loop prompt document (``config/loop_prompts.yaml``).

The prompt bodies are data, not Python literals. This module is the one
loader for the catalog document and its code-owned tails. Every prompt
consumer (harness, planner/worker/verifier prompts, roles, blindspot and
context compaction) reads through here, so tuning a prompt never requires
editing code.

The document is re-read when its mtime changes; a manually edited YAML
file takes effect on the next prompt render without a process restart.
Missing or malformed documents degrade to an empty catalog so callers
keep their existing safe fallbacks instead of crashing a loop.
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Any

_DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "loop_prompts.yaml"
_ENV_KEY = "LAZYOWN_PROMPT_DOCUMENT"
_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"key": None, "data": {}}


def document_path() -> Path:
    """Return the configured catalog document path.

    Returns:
        Path from ``LAZYOWN_PROMPT_DOCUMENT`` when set, else the repo
        ``config/loop_prompts.yaml``.
    """
    override = str(os.environ.get(_ENV_KEY, "") or "").strip()
    return Path(override).expanduser() if override else _DEFAULT_PATH


def _empty() -> dict[str, Any]:
    return {"version": 0, "description": "", "prompts": {}, "tails": {}}


def load_document(*, force: bool = False) -> dict[str, Any]:
    """Load and normalize the prompt document, cached by path and mtime.

    Args:
        force: Bypass the mtime cache and re-read the file.

    Returns:
        Mapping with ``version``, ``description``, ``prompts`` and ``tails``.
        A missing or unreadable file returns an empty catalog.
    """
    path = document_path()
    try:
        stat = path.stat()
        key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return _empty()
    with _LOCK:
        if not force and _CACHE.get("key") == key:
            return dict(_CACHE["data"])
        data = _empty()
        try:
            import yaml

            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                prompts = raw.get("prompts")
                tails = raw.get("tails")
                data = {
                    "version": raw.get("version", 1),
                    "description": str(raw.get("description", "") or ""),
                    "prompts": prompts if isinstance(prompts, dict) else {},
                    "tails": tails if isinstance(tails, dict) else {},
                }
        except Exception:
            data = _empty()
        _CACHE["key"] = key
        _CACHE["data"] = data
        return dict(data)


def reset_cache() -> None:
    """Clear the in-process document cache."""
    with _LOCK:
        _CACHE["key"] = None
        _CACHE["data"] = {}


def document_fingerprint() -> str:
    """Return a short SHA-256 fingerprint of the raw document file.

    Returns:
        Hex digest, or an empty string when the document is unreadable.
    """
    try:
        raw = document_path().read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(raw).hexdigest()


def document_version() -> int:
    """Return the integer document version, or 0 when unavailable."""
    try:
        return int(load_document().get("version", 0) or 0)
    except (TypeError, ValueError):
        return 0


def all_specs() -> dict[str, dict[str, Any]]:
    """Return every prompt spec keyed by stable prompt id."""
    prompts = load_document().get("prompts") or {}
    return {str(key): dict(value) for key, value in prompts.items() if isinstance(value, dict)}


def spec(prompt_id: str) -> dict[str, Any]:
    """Return one prompt spec (empty mapping when unknown)."""
    return dict(all_specs().get(str(prompt_id or "").strip(), {}) or {})


def known_ids() -> list[str]:
    """Return prompt ids in document order."""
    return list(all_specs().keys())


def body(prompt_id: str) -> str:
    """Return the default raw template body for one prompt id."""
    return str(spec(prompt_id).get("body", "") or "")


def tail(name: str) -> str:
    """Return one code-owned prompt tail body from the document."""
    tails = load_document().get("tails") or {}
    entry = tails.get(str(name or "").strip())
    if isinstance(entry, dict):
        return str(entry.get("body", "") or "")
    if isinstance(entry, str):
        return entry
    return ""


__all__ = [
    "all_specs",
    "body",
    "document_fingerprint",
    "document_path",
    "document_version",
    "known_ids",
    "load_document",
    "reset_cache",
    "spec",
    "tail",
]
