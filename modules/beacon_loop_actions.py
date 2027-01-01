"""Editable YAML catalogue of beacon_loop actions (``config/beacon_loop.yaml``).

The beacon loop walks a curated ladder of actions per platform and phase
(awareness, discovery, privesc, docker escape, exfiltration, persistence).
This module owns that document: one loader with mtime caching, structural
validation, command policy checks and allowlisted mutations shared by the
``lazy_orchestrator`` admin console and the Flask loop configurator.

The document is re-read when its mtime changes, so a manual YAML edit takes
effect on the next loop round without a process restart. A missing or
malformed document fails closed: ``load_document`` raises and the last good
cached document is preserved (the planner falls back to built-in defaults).
"""

from __future__ import annotations

import copy
import hashlib
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

_DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "beacon_loop.yaml"
_ENV_KEY = "LAZYOWN_BEACON_LOOP_ACTIONS"
_LOCK = threading.RLock()
_CACHE: dict[str, Any] = {"key": None, "data": {}}
_log = logging.getLogger(__name__)

SCHEMA = "beacon-loop-actions/v1"
PLATFORMS = ("linux", "windows")
PHASES = ("awareness", "discovery", "privesc", "docker_escape", "exfil", "persistence")
MAX_ACTION_LENGTH = 400
DEFAULT_PHASE_GATES: dict[str, tuple[str, ...]] = {
    "exfil": ("exfil", "loot", "data", "shadow", "dump"),
    "persistence": ("persist", "surviv", "reboot", "startup"),
    "docker_escape": ("docker", "escape", "container", "host"),
}
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_DEFAULT_FALLBACK_PREFIXES = ("bof:", "blister:", "discover:", "portscan:", "exfil:", "escalatelin:", "persist:")


class BeaconActionsError(RuntimeError):
    """Raised when the action document is missing or malformed."""


def document_path() -> Path:
    """Return the configured action document path.

    Returns:
        Path from ``LAZYOWN_BEACON_LOOP_ACTIONS`` when set, else the repo
        ``config/beacon_loop.yaml``.
    """
    override = str(os.environ.get(_ENV_KEY, "") or "").strip()
    return Path(override).expanduser() if override else _DEFAULT_PATH


def _default_phases() -> list[str]:
    return list(PHASES)


def _normalize_platforms(raw: Any) -> dict[str, dict[str, list[str]]]:
    """Validate and normalize the ``platforms`` mapping."""
    if not isinstance(raw, dict):
        raise ValueError("platforms must be a mapping")
    unknown = sorted(key for key in raw if str(key) not in PLATFORMS)
    if unknown:
        raise ValueError(f"unknown platform(s): {', '.join(unknown)}")
    platforms: dict[str, dict[str, list[str]]] = {name: {} for name in PLATFORMS}
    for name in PLATFORMS:
        block = raw.get(name)
        if block is None:
            continue
        if not isinstance(block, dict):
            raise ValueError(f"platform {name} must be a mapping of phase to commands")
        for phase, entries in block.items():
            phase_name = str(phase)
            if phase_name not in PHASES:
                raise ValueError(f"unknown phase on {name}: {phase_name}")
            if entries is None:
                platforms[name][phase_name] = []
                continue
            if not isinstance(entries, list):
                raise ValueError(f"{name}.{phase_name} must be a list of commands")
            commands: list[str] = []
            for entry in entries:
                if not isinstance(entry, str):
                    raise ValueError(
                        f"{name}.{phase_name} entries must be quoted strings "
                        f"(YAML parsed {entry!r} as a non-string)"
                    )
                text = entry.strip()
                if not text:
                    continue
                if len(text) > MAX_ACTION_LENGTH or _CONTROL_CHARS_RE.search(text):
                    raise ValueError(f"invalid action on {name}.{phase_name}: {text[:60]!r}")
                commands.append(text)
            platforms[name][phase_name] = commands
    return platforms


def _normalize_phase_gates(raw: Any) -> dict[str, list[str]]:
    """Validate and normalize the goal keyword gates."""
    gates: dict[str, list[str]] = {phase: list(words) for phase, words in DEFAULT_PHASE_GATES.items()}
    if raw is None:
        return gates
    if not isinstance(raw, dict):
        raise ValueError("phase_gates must be a mapping")
    for phase, words in raw.items():
        phase_name = str(phase)
        if phase_name not in PHASES:
            raise ValueError(f"unknown phase gate: {phase_name}")
        if words is None:
            gates[phase_name] = []
            continue
        if not isinstance(words, list):
            raise ValueError(f"phase_gates.{phase_name} must be a list of words")
        gates[phase_name] = [str(word).strip().lower() for word in words if str(word).strip()]
    return gates


def _normalize_document(raw: Any) -> dict[str, Any]:
    """Return the canonical document shape or raise ``ValueError``."""
    if not isinstance(raw, dict):
        raise ValueError("document root must be a mapping")
    phases_raw = raw.get("phases")
    if phases_raw is None:
        phases = _default_phases()
    else:
        if not isinstance(phases_raw, list):
            raise ValueError("phases must be a list")
        phases = []
        for item in phases_raw:
            name = str(item or "").strip()
            if name not in PHASES:
                raise ValueError(f"unknown phase in phases: {name}")
            if name not in phases:
                phases.append(name)
        if not phases:
            phases = _default_phases()
    return {
        "version": int(raw.get("version", 1) or 1),
        "description": str(raw.get("description", "") or ""),
        "phases": phases,
        "phase_gates": _normalize_phase_gates(raw.get("phase_gates")),
        "platforms": _normalize_platforms(raw.get("platforms") or {}),
    }


def load_document(*, force: bool = False) -> dict[str, Any]:
    """Load and normalize the action document, cached by path and mtime.

    Args:
        force: Bypass the mtime cache and re-read the file.

    Returns:
        Deep copy of the normalized document.

    Raises:
        BeaconActionsError: The document is missing, unreadable or malformed.
            The last good cached document is preserved.
    """
    path = document_path()
    try:
        stat = path.stat()
        key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    except OSError as exc:
        _log.error("beacon loop actions unavailable at %s: %s", path, exc)
        raise BeaconActionsError(f"beacon loop actions unavailable: {path}") from exc
    with _LOCK:
        if not force and _CACHE.get("key") == key:
            return copy.deepcopy(_CACHE["data"])
        try:
            import yaml

            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            data = _normalize_document(raw)
            if not any(any(cmds for cmds in platform.values()) for platform in data["platforms"].values()):
                raise ValueError("document has no actions")
        except Exception as exc:
            _log.error("beacon loop actions invalid at %s: %s", path, exc)
            raise BeaconActionsError(f"beacon loop actions invalid: {path}: {exc}") from exc
        _CACHE["key"] = key
        _CACHE["data"] = data
        return copy.deepcopy(data)


def reset_cache() -> None:
    """Clear the in-process document cache."""
    with _LOCK:
        _CACHE["key"] = None
        _CACHE["data"] = {}


def document_fingerprint() -> str:
    """Return a short SHA-256 fingerprint of the raw document file."""
    try:
        raw = document_path().read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(raw).hexdigest()


def _policy() -> tuple[tuple[str, ...], tuple[str, ...], re.Pattern[str]]:
    """Return the command policy from ``beacon_loop`` (single home)."""
    try:
        from modules.beacon_loop import _SHELL_FORBIDDEN_RE, CAPABILITY_PREFIXES, FORBIDDEN_COMMANDS

        return tuple(CAPABILITY_PREFIXES), tuple(FORBIDDEN_COMMANDS), _SHELL_FORBIDDEN_RE
    except Exception:
        return _DEFAULT_FALLBACK_PREFIXES, (), re.compile(r"[;&|`$()<>\n\r\"'\\]")


def validate_action(command: Any) -> str:
    """Validate one beacon action and return its canonical text.

    A command is accepted when it carries a capability prefix
    (``discover:``, ``portscan:``, ``bof:``, ``blister:``, ``exfil:`` ...)
    or is a metacharacter-free read-only shell probe without any forbidden
    destructive token.

    Args:
        command: Candidate action text.

    Returns:
        Stripped command text.

    Raises:
        ValueError: The action is empty, too long, contains control
            characters, shell metacharacters or a forbidden token.
    """
    text = str(command or "").strip()
    if not text:
        raise ValueError("action must not be empty")
    if len(text) > MAX_ACTION_LENGTH:
        raise ValueError(f"action exceeds {MAX_ACTION_LENGTH} characters")
    if _CONTROL_CHARS_RE.search(text):
        raise ValueError("action must be a single line without control characters")
    prefixes, forbidden, shell_re = _policy()
    lowered = text.lower()
    for token in forbidden:
        if token in lowered:
            raise ValueError(f"action contains forbidden token: {token}")
    if text.startswith(prefixes):
        return text
    if shell_re.search(text):
        raise ValueError("action contains shell metacharacters")
    return text


def phases() -> list[str]:
    """Return the configured phase order."""
    return list(load_document()["phases"])


def phase_gate_words(phase: str) -> list[str]:
    """Return the goal keywords that enable one phase."""
    gates = load_document()["phase_gates"]
    return list(gates.get(str(phase or ""), ()))


def platforms() -> dict[str, dict[str, list[str]]]:
    """Return every platform's phase actions."""
    return load_document()["platforms"]


def platform_actions(platform: str) -> dict[str, list[str]]:
    """Return one platform's phase → commands mapping.

    Args:
        platform: ``linux`` or ``windows``.

    Returns:
        Mapping of phase name to command list (missing phases default to
        all known phase names with empty lists).

    Raises:
        KeyError: Unknown platform.
    """
    key = str(platform or "").strip().lower()
    if key not in PLATFORMS:
        raise KeyError(f"unknown platform: {platform}")
    data = load_document()["platforms"].get(key) or {}
    return {phase: list(data.get(phase, [])) for phase in load_document()["phases"]}


def phase_commands(platform: str, phase: str) -> list[str]:
    """Return the commands configured for one platform phase."""
    actions = platform_actions(platform)
    if str(phase) not in actions:
        raise KeyError(f"unknown phase: {phase}")
    return actions[str(phase)]


def ladder(platform: str) -> list[tuple[str, list[str]]]:
    """Return the ordered ``(phase, commands)`` ladder for one platform.

    Only non-empty phases are included, in document phase order.
    """
    actions = platform_actions(platform)
    return [(phase, list(actions[phase])) for phase in load_document()["phases"] if actions.get(phase)]


def allowed_shell_commands() -> frozenset[str]:
    """Return every configured shell (non capability) action across platforms."""
    prefixes, _forbidden, _shell_re = _policy()
    allowed: set[str] = set()
    try:
        data = load_document()
    except BeaconActionsError:
        return frozenset()
    for platform in data["platforms"].values():
        for commands in platform.values():
            for command in commands:
                if not command.startswith(prefixes):
                    allowed.add(command)
    return frozenset(allowed)


def catalogue() -> dict[str, Any]:
    """Return the JSON-safe admin snapshot of the action document."""
    data = load_document()
    return {
        "schema": SCHEMA,
        "version": data["version"],
        "description": data["description"],
        "path": str(document_path()),
        "fingerprint": document_fingerprint(),
        "phases": list(data["phases"]),
        "phase_gates": {phase: list(words) for phase, words in data["phase_gates"].items()},
        "platforms": {
            name: {phase: list(commands) for phase, commands in actions.items()}
            for name, actions in data["platforms"].items()
        },
        "allowed_shell": sorted(allowed_shell_commands()),
    }


def _check_target(platform: str, phase: str) -> tuple[str, str]:
    platform_key = str(platform or "").strip().lower()
    if platform_key not in PLATFORMS:
        raise ValueError(f"unknown platform: {platform}")
    phase_key = str(phase or "").strip()
    if phase_key not in PHASES:
        raise ValueError(f"unknown phase: {phase}")
    return platform_key, phase_key


def _write_document(data: dict[str, Any]) -> None:
    """Persist the normalized document atomically."""
    import yaml

    from core.atomic_store import file_lock, write_text_atomic

    path = document_path()
    ordered = {
        "version": data["version"],
        "description": data["description"],
        "phases": list(data["phases"]),
        "phase_gates": {phase: list(words) for phase, words in data["phase_gates"].items()},
        "platforms": {
            name: {phase: list(commands) for phase, commands in actions.items()}
            for name, actions in data["platforms"].items()
        },
    }
    text = yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True)
    with file_lock(path):
        write_text_atomic(path, text)
    reset_cache()


def _read_for_write() -> dict[str, Any]:
    try:
        return load_document(force=True)
    except BeaconActionsError as exc:
        raise ValueError(str(exc)) from exc


def set_actions(platform: str, phase: str, commands: list[str]) -> dict[str, Any]:
    """Replace the command list of one platform phase.

    Args:
        platform: ``linux`` or ``windows``.
        phase: One of :data:`PHASES`.
        commands: New ordered command list; every entry is validated.

    Returns:
        Fresh admin catalogue.

    Raises:
        ValueError: Unknown target or invalid command.
    """
    platform_key, phase_key = _check_target(platform, phase)
    if not isinstance(commands, (list, tuple)):
        raise ValueError("commands must be a list")
    validated = [validate_action(entry) for entry in commands]
    with _LOCK:
        data = _read_for_write()
        data["platforms"][platform_key][phase_key] = validated
        _write_document(data)
    return catalogue()


def add_action(platform: str, phase: str, command: str) -> dict[str, Any]:
    """Append one validated action to a platform phase."""
    platform_key, phase_key = _check_target(platform, phase)
    validated = validate_action(command)
    with _LOCK:
        data = _read_for_write()
        bucket = data["platforms"][platform_key].setdefault(phase_key, [])
        if validated in bucket:
            raise ValueError(f"action already present in {platform_key}.{phase_key}: {validated}")
        bucket.append(validated)
        _write_document(data)
    return catalogue()


def update_action(platform: str, phase: str, index: int, command: str) -> dict[str, Any]:
    """Replace one action by index inside a platform phase."""
    platform_key, phase_key = _check_target(platform, phase)
    validated = validate_action(command)
    try:
        position = int(index)
    except (TypeError, ValueError) as exc:
        raise ValueError("index must be an integer") from exc
    with _LOCK:
        data = _read_for_write()
        bucket = data["platforms"][platform_key].setdefault(phase_key, [])
        if position < 0 or position >= len(bucket):
            raise ValueError(f"index out of range for {platform_key}.{phase_key}: {position}")
        if validated != bucket[position] and validated in bucket:
            raise ValueError(f"action already present in {platform_key}.{phase_key}: {validated}")
        bucket[position] = validated
        _write_document(data)
    return catalogue()


def remove_action(platform: str, phase: str, index: int) -> dict[str, Any]:
    """Remove one action by index from a platform phase."""
    platform_key, phase_key = _check_target(platform, phase)
    try:
        position = int(index)
    except (TypeError, ValueError) as exc:
        raise ValueError("index must be an integer") from exc
    with _LOCK:
        data = _read_for_write()
        bucket = data["platforms"][platform_key].setdefault(phase_key, [])
        if position < 0 or position >= len(bucket):
            raise ValueError(f"index out of range for {platform_key}.{phase_key}: {position}")
        del bucket[position]
        _write_document(data)
    return catalogue()


def normalize_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate one admin patch without writing anything.

    Args:
        patch: Mapping with ``platform``, ``phase`` and ``op`` in
            ``add|remove|update|set``; ``command`` for add/update/set and
            ``index`` for remove/update.

    Returns:
        Normalized patch ready for :func:`apply_patch`.

    Raises:
        ValueError: Unknown key, invalid operation or invalid command.
    """
    if not isinstance(patch, dict):
        raise ValueError("beacon_loop patch must be a mapping")
    allowed_keys = {"platform", "phase", "op", "command", "commands", "index"}
    unknown = sorted(key for key in patch if key not in allowed_keys)
    if unknown:
        raise ValueError(f"unknown beacon_loop key(s): {', '.join(unknown)}")
    op = str(patch.get("op", "") or "").strip().lower()
    platform = str(patch.get("platform", "") or "").strip()
    phase = str(patch.get("phase", "") or "").strip()
    platform_key, phase_key = _check_target(platform, phase)
    if op == "add":
        return {
            "op": op,
            "platform": platform_key,
            "phase": phase_key,
            "command": validate_action(patch.get("command", "")),
        }
    if op == "update":
        return {
            "op": op,
            "platform": platform_key,
            "phase": phase_key,
            "index": _patch_index(patch.get("index")),
            "command": validate_action(patch.get("command", "")),
        }
    if op == "remove":
        return {
            "op": op,
            "platform": platform_key,
            "phase": phase_key,
            "index": _patch_index(patch.get("index")),
        }
    if op == "set":
        commands = patch.get("commands", [])
        if not isinstance(commands, (list, tuple)):
            raise ValueError("commands must be a list")
        return {
            "op": op,
            "platform": platform_key,
            "phase": phase_key,
            "commands": [validate_action(entry) for entry in commands],
        }
    raise ValueError(f"unknown beacon_loop op: {op}")


def _patch_index(raw: Any) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("index must be an integer") from exc
    if value < 0:
        raise ValueError("index must be non-negative")
    return value


def apply_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """Apply one allowlisted mutation received from an admin surface.

    Args:
        patch: Mapping with ``platform``, ``phase`` and ``op`` in
            ``add|remove|update|set``; ``command`` for add/update/set and
            ``index`` for remove/update.

    Returns:
        Fresh admin catalogue.

    Raises:
        ValueError: Unknown key, invalid operation or invalid command.
    """
    clean = normalize_patch(patch)
    if clean["op"] == "add":
        return add_action(clean["platform"], clean["phase"], clean["command"])
    if clean["op"] == "update":
        return update_action(clean["platform"], clean["phase"], clean["index"], clean["command"])
    if clean["op"] == "remove":
        return remove_action(clean["platform"], clean["phase"], clean["index"])
    return set_actions(clean["platform"], clean["phase"], clean["commands"])


__all__ = [
    "BeaconActionsError",
    "MAX_ACTION_LENGTH",
    "PHASES",
    "PLATFORMS",
    "SCHEMA",
    "add_action",
    "allowed_shell_commands",
    "apply_patch",
    "catalogue",
    "document_fingerprint",
    "document_path",
    "ladder",
    "load_document",
    "normalize_patch",
    "phase_commands",
    "phase_gate_words",
    "phases",
    "platform_actions",
    "platforms",
    "remove_action",
    "reset_cache",
    "set_actions",
    "update_action",
    "validate_action",
]
