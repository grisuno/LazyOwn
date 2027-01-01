"""Operator overrides for harness prompts and wrap-up bodies.

Single persistence home for the Loop Console prompt editor. Only the
editable body is stored here; code-owned policy (artifact tail, disabled
tools, turn budget) still comes from the harness at render time, so an
override can never silence a guardrail.

Store layout (``sessions/lazy/prompt_overrides.json``)::

    {
      "prompts": {"planner": "..."},
      "writeups": {},
      "wrapups": {"worker|per_run": "..."},
      "bodies": {"worker_text_tool_header": "..."}
    }
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from modules.loop.paths import load_json, save_json, store_path

AGENT_KEYS = ("goals", "planner", "worker", "mainagent", "reporter", "retester")
WRAPUP_FAMILIES = ("per_run", "task_timeout")
STORE_NAME = "prompt_overrides.json"
VERSIONS_NAME = "prompt_versions.jsonl"

_LOCK = threading.Lock()
_VERSION_LOCK = threading.Lock()
_VERSION_HISTORY_LIMIT = 500
MAX_PROMPT_TEXT_BYTES = 1_048_576


def _key(agent: str) -> str | None:
    """Return the canonical agent key or ``None`` when unknown."""
    value = str(agent or "").strip().lower()
    return value if value in AGENT_KEYS else None


def _family(family: str) -> str:
    """Return the canonical wrap-up family (default ``per_run``)."""
    value = str(family or "").strip().lower().replace("-", "_")
    return value if value in WRAPUP_FAMILIES else "per_run"


def _load() -> dict[str, Any]:
    """Load the override payload with both sections present."""
    try:
        raw = load_json(store_path(STORE_NAME), {"prompts": {}, "wrapups": {}, "bodies": {}})
    except (OSError, ValueError):
        raw = {"prompts": {}, "wrapups": {}, "bodies": {}}
    if not isinstance(raw, dict):
        raw = {}
    prompts = raw.get("prompts")
    wrapups = raw.get("wrapups")
    bodies = raw.get("bodies")
    raw["prompts"] = prompts if isinstance(prompts, dict) else {}
    raw["wrapups"] = wrapups if isinstance(wrapups, dict) else {}
    raw["bodies"] = bodies if isinstance(bodies, dict) else {}
    raw.pop("writeups", None)
    return raw


def _save(payload: dict[str, Any]) -> None:
    """Persist the override payload atomically, best effort."""
    with _LOCK:
        save_json(store_path(STORE_NAME), payload)


def overrides() -> dict[str, str]:
    """Return every prompt override keyed by agent lane."""
    return {str(k): str(v) for k, v in _load().get("prompts", {}).items()}


def _pack_body(agent: str) -> str:
    """Return a prompt-pack body for one lane (empty when none configured).

    Packs are the operator-authored markdown blocks managed by
    ``lazypack``: a block named ``loop-<agent>`` (for example
    ``loop-planner``) inside any configured target feeds the loop when no
    explicit override is stored. This is the single bridge between prompt
    packs and harness prompts; nothing else reads them.

    Args:
        agent: Canonical lane key.

    Returns:
        The first matching block body, or an empty string.
    """
    try:
        from pathlib import Path

        from modules.lazy_promptpacks import block_body
        from modules.orchestrator_config import prompt_packs_config

        name = f"loop-{agent}"
        for raw in prompt_packs_config().get("targets") or []:
            path = Path(str(raw)).expanduser()
            if not path.is_file():
                continue
            body = block_body(path.read_text(encoding="utf-8", errors="replace"), name)
            if body:
                return body
    except Exception:
        return ""
    return ""


def override(agent: str) -> str:
    """Return the stored body for one agent lane.

    Precedence: explicit stored override, then a ``loop-<agent>`` prompt
    pack block from the configured targets, then empty (harness default).
    """
    key = _key(agent)
    if key is None:
        return ""
    stored = str(_load().get("prompts", {}).get(key, "") or "")
    return stored or _pack_body(key)


def _versions_path() -> Path:
    """Return the append-only prompt version history path."""
    return store_path(VERSIONS_NAME)


def _read_versions() -> list[dict[str, Any]]:
    """Read every version record, ignoring malformed lines."""
    path = _versions_path()
    rows: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("prompt_id"):
                    rows.append(row)
    except OSError:
        return []
    return rows


def _record_version(
    prompt_id: str,
    body: str,
    *,
    action: str = "set",
    source: str = "admin",
    note: str = "",
) -> dict[str, Any]:
    """Append one immutable prompt revision and return its metadata.

    Raises:
        OSError: The revision could not be persisted.
    """
    from core.atomic_store import file_lock

    key = str(prompt_id or "").strip()
    text = str(body or "")
    if len(text.encode("utf-8")) > MAX_PROMPT_TEXT_BYTES:
        raise ValueError(f"prompt body exceeds {MAX_PROMPT_TEXT_BYTES} bytes")
    path = _versions_path()
    with _VERSION_LOCK, file_lock(path):
        rows = _read_versions()
        version = sum(1 for row in rows if str(row.get("prompt_id", "")) == key) + 1
        record = {
            "prompt_id": key,
            "version": version,
            "ts": time.time(),
            "action": str(action or "set"),
            "source": str(source or "admin")[:120],
            "note": str(note or "")[:240],
            "chars": len(text),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "body": text,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record


def history_stats() -> dict[str, dict[str, int]]:
    """Return revision count and latest version per prompt from the store."""
    stats: dict[str, dict[str, int]] = {}
    for row in _read_versions():
        pid = str(row.get("prompt_id", ""))
        if not pid:
            continue
        slot = stats.setdefault(pid, {"count": 0, "version": 0})
        slot["count"] += 1
        try:
            slot["version"] = max(slot["version"], int(row.get("version", 0) or 0))
        except (TypeError, ValueError):
            continue
    return stats


def versions(prompt_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
    """Return stored prompt revisions newest first.

    Args:
        prompt_id: Optional prompt id filter (empty returns all prompts).
        limit: Maximum rows returned (clamped to 1..500).

    Returns:
        Version records including body, hash, action, source and note.
    """
    wanted = str(prompt_id or "").strip()
    bound = max(1, min(int(limit or 100), _VERSION_HISTORY_LIMIT))
    rows = _read_versions()
    if wanted:
        rows = [row for row in rows if str(row.get("prompt_id", "")) == wanted]
    return list(reversed(rows[-bound:]))


def version(prompt_id: str, version_number: int) -> dict[str, Any]:
    """Return one stored revision for a prompt (empty when absent)."""
    wanted = str(prompt_id or "").strip()
    try:
        target = int(version_number)
    except (TypeError, ValueError):
        return {}
    for row in _read_versions():
        if str(row.get("prompt_id", "")) == wanted and int(row.get("version", 0) or 0) == target:
            return dict(row)
    return {}


def current_version(prompt_id: str) -> int:
    """Return the latest recorded revision number for one prompt (0 if none)."""
    wanted = str(prompt_id or "").strip()
    latest = 0
    for row in _read_versions():
        if str(row.get("prompt_id", "")) == wanted:
            try:
                latest = max(latest, int(row.get("version", 0) or 0))
            except (TypeError, ValueError):
                continue
    return latest


def set_override(agent: str, text: str, *, source: str = "admin", note: str = "") -> dict:
    """Store one agent body override and append a prompt revision.

    Args:
        agent: Lane key (``goals``, ``planner``, ``worker``, ...).
        text: Prompt body; blank removes the override.
        source: Who/what changed the prompt (operator, experiment, restore).
        note: Optional experiment/change note kept in version history.

    Returns:
        ``{"agent", "text", "stored": bool, "version": int}``.

    Raises:
        ValueError: Unknown lane key.
    """
    key = _key(agent)
    if key is None:
        raise ValueError(f"unknown agent lane: {agent!r}")
    body = str(text or "")
    if body.strip():
        from modules.loop import loop_prompts

        loop_prompts.validate(key, body)
    payload = _load()
    record = _record_version(key, body, action="set" if body.strip() else "clear", source=source, note=note)
    if body.strip():
        payload["prompts"][key] = body
    else:
        payload["prompts"].pop(key, None)
    _save(payload)
    return {
        "agent": key,
        "text": body,
        "stored": bool(body.strip()),
        "version": int(record.get("version", 0) or 0),
    }


def clear_override(agent: str) -> bool:
    """Remove one agent body override.

    Args:
        agent: Lane key.

    Returns:
        True when an override existed and was removed.
    """
    key = _key(agent)
    if key is None:
        return False
    payload = _load()
    if key not in payload["prompts"]:
        return False
    _record_version(key, "", action="clear", source="admin", note="")
    payload["prompts"].pop(key, None)
    _save(payload)
    return True


def wrapup_key(agent: str, family: str = "per_run") -> str:
    """Return the compound wrap-up store key ``agent|family``."""
    return f"{str(agent or '').strip().lower()}|{_family(family)}"


def wrapup_overrides() -> dict[str, str]:
    """Return every wrap-up override keyed by ``agent|family``."""
    return {str(k): str(v) for k, v in _load().get("wrapups", {}).items()}


def wrapup_override(agent: str, family: str = "per_run") -> str:
    """Return the stored wrap-up body for one lane/family (empty when unset)."""
    return str(_load().get("wrapups", {}).get(wrapup_key(agent, family), "") or "")


def set_wrapup(agent: str, family: str, text: str, *, source: str = "admin", note: str = "") -> dict:
    """Store one wrap-up body override and append a prompt revision.

    Args:
        agent: Lane key.
        family: ``per_run`` or ``task_timeout``.
        text: Prompt body; blank removes the override.
        source: Who/what changed the prompt.
        note: Optional experiment/change note.

    Returns:
        ``{"agent", "family", "text", "stored", "version"}``.

    Raises:
        ValueError: The body fails prompt validation.
    """
    key = _key(agent) or str(agent or "").strip().lower()
    kind = _family(family)
    body = str(text or "")
    if body.strip():
        from modules.loop import loop_prompts

        loop_prompts.validate(f"wrapup:{key}:{kind}", body)
    payload = _load()
    compound = f"{key}|{kind}"
    record = _record_version(
        f"wrapup:{key}:{kind}",
        body,
        action="set" if body.strip() else "clear",
        source=source,
        note=note,
    )
    if body.strip():
        payload["wrapups"][compound] = body
    else:
        payload["wrapups"].pop(compound, None)
    _save(payload)
    return {
        "agent": key,
        "family": kind,
        "text": body,
        "stored": bool(body.strip()),
        "version": int(record.get("version", 0) or 0),
    }


def clear_wrapup(agent: str, family: str) -> bool:
    """Remove one wrap-up override.

    Args:
        agent: Lane key.
        family: ``per_run`` or ``task_timeout``.

    Returns:
        True when an override existed and was removed.
    """
    payload = _load()
    compound = wrapup_key(agent, family)
    if compound not in payload["wrapups"]:
        return False
    _record_version(f"wrapup:{compound.replace('|', ':')}", "", action="clear", source="admin", note="")
    payload["wrapups"].pop(compound, None)
    _save(payload)
    return True


def body_overrides() -> dict[str, str]:
    """Return every catalog prompt body override keyed by prompt id."""
    return {str(k): str(v) for k, v in _load().get("bodies", {}).items()}


def body_override(prompt_id: str) -> str:
    """Return the stored body for one prompt-catalog id (empty when unset)."""
    return str(_load().get("bodies", {}).get(str(prompt_id or "").strip(), "") or "")


def set_body(prompt_id: str, text: str, *, source: str = "admin", note: str = "") -> dict[str, Any]:
    """Store or clear one catalog prompt body override and record a revision.

    Args:
        prompt_id: Stable prompt-catalog id.
        text: Prompt template body; blank removes the override.
        source: Who/what changed the prompt.
        note: Optional experiment/change note.

    Returns:
        ``{"prompt_id", "text", "stored", "version"}``.

    Raises:
        ValueError: The prompt id is empty.
    """
    key = str(prompt_id or "").strip()
    if not key:
        raise ValueError("prompt_id is required")
    body = str(text or "")
    payload = _load()
    record = _record_version(key, body, action="set" if body.strip() else "clear", source=source, note=note)
    if body.strip():
        payload["bodies"][key] = body
    else:
        payload["bodies"].pop(key, None)
    _save(payload)
    return {
        "prompt_id": key,
        "text": body,
        "stored": bool(body.strip()),
        "version": int(record.get("version", 0) or 0),
    }


def clear_body(prompt_id: str) -> bool:
    """Remove one catalog prompt body override.

    Args:
        prompt_id: Stable prompt-catalog id.

    Returns:
        True when an override existed and was removed.
    """
    key = str(prompt_id or "").strip()
    payload = _load()
    if key not in payload["bodies"]:
        return False
    _record_version(key, "", action="clear", source="admin", note="")
    payload["bodies"].pop(key, None)
    _save(payload)
    return True


def snapshot() -> dict[str, Any]:
    """Return the whole override payload plus the editable lane catalogue."""
    payload = _load()
    return {
        "prompts": dict(payload.get("prompts", {})),
        "wrapups": dict(payload.get("wrapups", {})),
        "bodies": dict(payload.get("bodies", {})),
        "agents": list(AGENT_KEYS),
        "families": list(WRAPUP_FAMILIES),
    }


__all__ = [
    "AGENT_KEYS",
    "STORE_NAME",
    "VERSIONS_NAME",
    "WRAPUP_FAMILIES",
    "current_version",
    "history_stats",
    "body_override",
    "body_overrides",
    "clear_body",
    "clear_override",
    "clear_wrapup",
    "override",
    "overrides",
    "set_body",
    "set_override",
    "set_wrapup",
    "snapshot",
    "version",
    "versions",
    "wrapup_key",
    "wrapup_override",
    "wrapup_overrides",
]
