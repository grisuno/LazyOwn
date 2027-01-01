"""Editable catalogue for every auto-loop LLM prompt.

The source of truth for prompt bodies and metadata is the YAML document
``config/loop_prompts.yaml`` (loaded by :mod:`modules.loop.prompt_doc`).
Operators override a prompt through :mod:`modules.loop.prompt_store`;
each override is versioned in ``sessions/lazy/prompt_versions.jsonl`` so
campaign outcomes can be correlated with the exact prompt revisions used.

Code-owned security tails (untrusted-data fences, artifact policy,
guardrail rules) are appended after rendering so an override can change
wording but cannot remove the boundary.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from modules.loop import harness_prompts, prompt_doc, prompt_store

TEMPLATE_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")


def _metadata(prompt_id: str) -> dict[str, Any]:
    """Return metadata for one prompt id with legacy fallbacks."""
    spec = prompt_doc.spec(prompt_id)
    if spec:
        return {
            "label": str(spec.get("label", prompt_id)),
            "kind": str(spec.get("kind", "system")),
            "lane": str(spec.get("lane", "")),
            "group": str(spec.get("group", "extra")),
            "description": str(spec.get("description", "")),
            "required_vars": list(spec.get("required_vars") or []),
            "default": str(spec.get("body", "")),
        }
    if prompt_id in prompt_store.AGENT_KEYS:
        return {
            "label": f"Harness {prompt_id} system prompt",
            "kind": "system",
            "lane": prompt_id,
            "group": "harness",
            "description": f"Editable body for the {prompt_id} harness lane; code tails stay appended.",
            "required_vars": sorted(set(TEMPLATE_RE.findall(harness_prompts.render_default(prompt_id)))),
            "default": harness_prompts.render_default(prompt_id),
        }
    wrap = _wrapup_meta(prompt_id)
    if wrap is not None:
        agent, family = wrap
        return {
            "label": f"Wrap-up {agent}/{family}",
            "kind": "user",
            "lane": agent,
            "group": "wrapup",
            "description": f"Settlement prompt for {agent} ({family}).",
            "required_vars": [],
            "default": harness_prompts.wrapup_prompt(agent, family),
        }
    return {
        "label": prompt_id,
        "kind": "system",
        "lane": "",
        "group": "extra",
        "description": "",
        "required_vars": [],
        "default": prompt_doc.body(prompt_id),
    }


def _legacy_ids() -> list[str]:
    ids: list[str] = []
    for agent in prompt_store.AGENT_KEYS:
        ids.append(agent)
    for agent in prompt_store.AGENT_KEYS:
        for family in prompt_store.WRAPUP_FAMILIES:
            if harness_prompts.wrapup_prompt(agent, family):
                ids.append(f"wrapup:{agent}:{family}")
    return ids


def _known_ids() -> list[str]:
    ids = prompt_doc.known_ids()
    if not ids:
        ids = _legacy_ids()
    return ids


def _wrapup_meta(prompt_id: str) -> tuple[str, str] | None:
    if not prompt_id.startswith("wrapup:"):
        return None
    parts = prompt_id.split(":", 2)
    if len(parts) != 3:
        return None
    return parts[1], parts[2]


def _extra_defaults() -> dict[str, dict[str, Any]]:
    """Compatibility snapshot of non-harness, non-wrapup catalog entries."""
    out: dict[str, dict[str, Any]] = {}
    for prompt_id in _known_ids():
        if prompt_id in prompt_store.AGENT_KEYS or _wrapup_meta(prompt_id) is not None:
            continue
        spec = _metadata(prompt_id)
        out[prompt_id] = {
            "label": spec["label"],
            "kind": spec["kind"],
            "lane": spec["lane"],
            "group": spec["group"],
            "description": spec["description"],
            "default": spec["default"],
        }
    return out


def _extra_defaults_public() -> dict[str, dict[str, Any]]:
    """Return the legacy extra-default snapshot on demand (no import-time I/O)."""
    return _extra_defaults()


def __getattr__(name: str) -> Any:
    """Resolve the legacy ``EXTRA_DEFAULTS`` export lazily."""
    if name == "EXTRA_DEFAULTS":
        return _extra_defaults_public()
    raise AttributeError(name)


def _variables(body: str) -> list[str]:
    return sorted(set(TEMPLATE_RE.findall(str(body or ""))))


def _safe_value(value: object) -> str:
    """Return one template value with nested braces neutralised."""
    return str(value).replace("{{", "{ {").replace("}}", "} }")


def _render(body: str, values: dict[str, Any] | None = None) -> str:
    """Render a template in one pass without re-expanding inserted values."""
    resolved = {str(key): _safe_value(value) for key, value in (values or {}).items()}
    return TEMPLATE_RE.sub(
        lambda match: resolved.get(match.group(1), match.group(0)),
        str(body or ""),
    )


def _is_wrapup(prompt_id: str) -> bool:
    return _wrapup_meta(prompt_id) is not None


def _default_for(prompt_id: str) -> str:
    key = str(prompt_id or "").strip()
    if key in prompt_store.AGENT_KEYS:
        return harness_prompts.render_default(key)
    wrap = _wrapup_meta(key)
    if wrap is not None:
        return harness_prompts.wrapup_prompt(wrap[0], wrap[1])
    return prompt_doc.body(key)


def default(prompt_id: str) -> str:
    """Return the raw default template for one prompt id."""
    return _default_for(str(prompt_id or "").strip())


def override(prompt_id: str) -> str:
    """Return the stored override for one prompt id (empty when unset)."""
    key = str(prompt_id or "").strip()
    if key in prompt_store.AGENT_KEYS:
        return prompt_store.override(key)
    wrap = _wrapup_meta(key)
    if wrap is not None:
        return prompt_store.wrapup_override(wrap[0], wrap[1])
    if prompt_doc.spec(key):
        return prompt_store.body_override(key)
    return ""


def validate(prompt_id: str, text: str) -> list[str]:
    """Validate an override against the prompt id and its template variables.

    Args:
        prompt_id: Stable prompt-catalog id.
        text: Candidate prompt body.

    Returns:
        Sorted template variable names used by the body.

    Raises:
        ValueError: Unknown prompt id or unknown template variable.
    """
    key = str(prompt_id or "").strip()
    known = set(_known_ids()) | set(prompt_store.AGENT_KEYS)
    if not key or (key not in known and not _is_wrapup(key)):
        raise ValueError(f"unknown prompt id: {key!r}")
    required = set(_metadata(key).get("required_vars") or [])
    allowed = set(_variables(default(key))) | required
    used = set(_variables(text))
    unknown = sorted(used - allowed)
    if unknown:
        raise ValueError(f"unknown template variable(s): {', '.join(unknown)}")
    missing = sorted(required - used)
    if missing:
        raise ValueError(f"missing required template variable(s): {', '.join(missing)}")
    return sorted(used)


def _system_tail() -> str:
    """Return the code-owned boundary tail for system prompts."""
    try:
        from modules.loop import boundary

        return boundary.CODE_TAIL
    except Exception:
        return ""


def effective_meta(prompt_id: str, values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the effective prompt plus the real source/revision metadata."""
    key = str(prompt_id or "").strip()
    if key in prompt_store.AGENT_KEYS:
        result = harness_prompts.effective_meta(key, values)
        return {
            "text": result["text"],
            "source": result["source"],
            "version": result["version"],
            "sha256": result["sha256"],
        }
    wrap = _wrapup_meta(key)
    if wrap is not None:
        result = harness_prompts.effective_wrapup_meta(wrap[0], wrap[1])
        return {
            "text": result["text"],
            "source": result["source"],
            "version": result["version"],
            "sha256": result["sha256"],
        }
    body = override(key)
    fallback = default(key)
    meta = _metadata(key)
    source = "default"
    if body.strip():
        allowed_vars = set(_variables(fallback)) | set(meta.get("required_vars") or [])
        unknown = set(_variables(body)) - allowed_vars
        if not unknown:
            source = "override"
        else:
            body = ""
    raw = body.strip() and body or fallback
    text = _render(raw, values)
    if meta.get("kind") == "system":
        tail = _system_tail()
        if tail and tail not in text:
            text = f"{text}\n\n{tail}"
    version = int(prompt_store.current_version(key) or 0) if source == "override" else 0
    return {
        "text": text,
        "source": source,
        "version": version,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
    }


def effective(prompt_id: str, values: dict[str, Any] | None = None) -> str:
    """Return the effective prompt body with an override applied and rendered."""
    return str(effective_meta(prompt_id, values)["text"])


def set_override(prompt_id: str, text: str, *, source: str = "admin", note: str = "") -> dict[str, Any]:
    """Store or clear an override for any catalogue prompt id."""
    key = str(prompt_id or "").strip()
    validate(key, text)
    if key in prompt_store.AGENT_KEYS:
        return prompt_store.set_override(key, text, source=source, note=note)
    wrap = _wrapup_meta(key)
    if wrap is not None:
        return prompt_store.set_wrapup(wrap[0], wrap[1], text, source=source, note=note)
    return prompt_store.set_body(key, text, source=source, note=note)


def clear_override(prompt_id: str) -> bool:
    """Clear one override from any catalogue section."""
    key = str(prompt_id or "").strip()
    if key in prompt_store.AGENT_KEYS:
        return prompt_store.clear_override(key)
    wrap = _wrapup_meta(key)
    if wrap is not None:
        return prompt_store.clear_wrapup(wrap[0], wrap[1])
    return prompt_store.clear_body(key)


def versions(prompt_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
    """Return version history rows for one prompt or the whole catalogue."""
    return prompt_store.versions(prompt_id, limit=limit)


def restore_version(prompt_id: str, version_number: int) -> dict[str, Any]:
    """Re-activate one historical prompt revision as a new current revision.

    Args:
        prompt_id: Stable prompt-catalog id.
        version_number: Revision number returned by :func:`versions`.

    Returns:
        Result from :func:`set_override` or ``{"prompt_id", "cleared": True}``.

    Raises:
        ValueError: Unknown prompt id, missing revision or invalid body.
    """
    key = str(prompt_id or "").strip()
    row = prompt_store.version(key, version_number)
    if not row:
        raise ValueError(f"unknown prompt version: {key}@{version_number}")
    if str(row.get("action", "")) == "clear" or not str(row.get("body", "")).strip():
        return {"prompt_id": key, "cleared": clear_override(key), "restored_version": int(version_number)}
    return set_override(
        key,
        str(row.get("body", "")),
        source=f"restore:{version_number}",
        note=f"restore version {version_number}",
    )


def document_info() -> dict[str, Any]:
    """Return identity metadata for the authoritative prompt document."""
    return {
        "path": str(prompt_doc.document_path()),
        "version": prompt_doc.document_version(),
        "fingerprint": prompt_doc.document_fingerprint(),
        "prompt_count": len(_known_ids()),
        "format": "yaml",
    }


def active_manifest() -> dict[str, Any]:
    """Return the active prompt revisions/hashes for outcome correlation.

    This is persisted with task outcomes so prompt experiments can be
    compared against EDR/gym results later (same campaign metrics, exact
    prompt revisions).
    """
    overrides: dict[str, dict[str, Any]] = {}
    ignored: list[str] = []
    for prompt_id in _known_ids():
        if not override(prompt_id).strip():
            continue
        meta = effective_meta(prompt_id)
        if meta["source"] == "override":
            overrides[prompt_id] = {
                "source": "override",
                "version": meta["version"],
                "sha256": meta["sha256"],
                "chars": len(str(meta["text"])),
            }
        else:
            ignored.append(prompt_id)
    # Include overrides for ids not in the document (legacy store entries).
    try:
        snap = prompt_store.snapshot()
    except Exception:
        snap = {}
    known = set(_known_ids())
    for section in ("prompts", "bodies"):
        for key, body in (snap.get(section) or {}).items():
            if key in known or key in overrides or not str(body).strip():
                continue
            overrides[str(key)] = {
                "version": prompt_store.current_version(str(key)),
                "sha256": hashlib.sha256(str(body).encode("utf-8")).hexdigest()[:16],
                "chars": len(str(body)),
            }
    for key, body in (snap.get("wrapups") or {}).items():
        pid = f"wrapup:{str(key).replace('|', ':')}"
        if not str(body).strip():
            continue
        overrides[pid] = {
            "version": prompt_store.current_version(pid),
            "sha256": hashlib.sha256(str(body).encode("utf-8")).hexdigest()[:16],
            "chars": len(str(body)),
        }
    doc = document_info()
    return {
        "document_version": doc["version"],
        "document_fingerprint": str(doc["fingerprint"])[:16],
        "overrides": overrides,
        "ignored_overrides": sorted(set(ignored)),
    }


def _entry(prompt_id: str, *, meta: dict[str, Any], stored: str, history: dict[str, Any]) -> dict[str, Any]:
    raw = stored or meta["default"]
    current = int(history.get(prompt_id, {}).get("version", 0) or 0)
    count = int(history.get(prompt_id, {}).get("count", 0) or 0)
    return {
        "id": prompt_id,
        "label": meta["label"],
        "kind": meta["kind"],
        "lane": meta["lane"],
        "group": meta["group"],
        "description": meta["description"],
        "default": meta["default"],
        "override": stored,
        "effective": raw,
        "variables": _variables(meta["default"]),
        "overridden": bool(stored.strip()),
        "version": current,
        "versions": count,
    }


def catalog() -> list[dict[str, Any]]:
    """Return every editable auto-loop prompt entry."""
    try:
        history = prompt_store.history_stats()
    except Exception:
        history = {}
    entries: list[dict[str, Any]] = []
    for prompt_id in _known_ids():
        meta = _metadata(prompt_id)
        entries.append(
            _entry(prompt_id, meta=meta, stored=override(prompt_id), history=history)
        )
    return entries


def preview(prompt_id: str, values: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render one prompt with supplied values and return metadata."""
    key = str(prompt_id or "").strip()
    known = set(_known_ids()) | set(prompt_store.AGENT_KEYS)
    if not key or (key not in known and not _is_wrapup(key)):
        raise ValueError(f"unknown prompt id: {key!r}")
    meta = _metadata(key)
    try:
        history = prompt_store.history_stats().get(key, {})
    except Exception:
        history = {}
    entry = _entry(key, meta=meta, stored=override(key), history={key: history})
    return {**entry, "preview": effective(key, values)}


__all__ = [
    "EXTRA_DEFAULTS",
    "active_manifest",
    "catalog",
    "clear_override",
    "default",
    "document_info",
    "effective",
    "effective_meta",
    "override",
    "preview",
    "restore_version",
    "set_override",
    "validate",
    "versions",
]
