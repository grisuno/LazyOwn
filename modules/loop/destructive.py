"""Destructive-command classification and the confirm-destructive gate.

One module owns the pattern table and the gate decision: the loop worker
consults :func:`confirmation_required` / :func:`bypass_confirmation`, the
Flask console and TUI edit ``orchestrator.confirm_destructive`` through
:func:`modules.orchestrator_config.set_confirm_destructive`, and the launch
flag ``--confirm-destructive`` / ``--no-confirm-destructive`` is stored per
task in the task store's ``launch_context``.

The bypass applies only to commands that already reached the confirmation
stage (``decision.action == "ask"`` or an opsec ``confirm`` gate). A
``deny`` verdict is never bypassed.
"""

from __future__ import annotations

import re
from typing import Any

DESTRUCTIVE_SCHEMA = "loop-destructive/v1"

DESTRUCTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rm-recursive", re.compile(r"\brm\s+(?:[^\n;&|]*\s)?(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|--recursive)\b", re.I)),
    ("rmdir-recursive", re.compile(r"\brmdir\s+(?:/[sq]\s+)+", re.I)),
    ("del-recursive", re.compile(r"\b(?:del|erase)\s+(?:/[fqsa]\s+)+", re.I)),
    ("rd-recursive", re.compile(r"\brd\s+/s\b", re.I)),
    ("remove-item-recursive", re.compile(r"\bremove-item\b[^\n;&|]*(?:-recurse|-force)", re.I)),
    ("format-drive", re.compile(r"\bformat\s+[a-z]:", re.I)),
    ("mkfs", re.compile(r"\bmkfs(?:\.\w+)?\b", re.I)),
    ("disk-partition", re.compile(r"\b(?:fdisk|parted|sgdisk|wipefs)\b[^\n;&|]*(?:/dev/|\brm\b|\bdelete\b|\bwipe\b)", re.I)),
    ("dd-device", re.compile(r"\bdd\b[^\n;&|]*\bof=/dev/", re.I)),
    ("redirect-device", re.compile(r">\s*/dev/(?:sd|hd|vd|nvme|disk)", re.I)),
    ("shred", re.compile(r"\bshred\b", re.I)),
    ("shutdown-reboot", re.compile(r"\b(?:shutdown|reboot|poweroff|halt)\b", re.I)),
    ("init-runlevel", re.compile(r"\binit\s+[06]\b", re.I)),
    ("shadow-copy-delete", re.compile(r"\bvssadmin\b[^\n;&|]*\bdelete\b", re.I)),
    ("backup-delete", re.compile(r"\bwbadmin\b[^\n;&|]*\bdelete\b", re.I)),
    ("wipe-free-space", re.compile(r"\bcipher\s+/w\b", re.I)),
    ("boot-config", re.compile(r"\bbcdedit\b[^\n;&|]*\b(?:/delete|/set)\b", re.I)),
    ("account-delete", re.compile(r"\bnet\s+(?:user|localgroup)\b[^\n;&|]*/delete\b", re.I)),
    ("userdel", re.compile(r"\b(?:userdel|deluser)\b", re.I)),
    ("registry-delete", re.compile(r"\breg\s+delete\b", re.I)),
    ("sql-drop", re.compile(r"\bdrop\s+(?:database|schema|table|tablespace)\b", re.I)),
    ("sql-delete-all", re.compile(r"\bdelete\s+from\s+[\w.\"`\[\]]+\s*(?:;|$)", re.I)),
    ("sql-truncate", re.compile(r"\btruncate\s+table\b", re.I)),
    ("firewall-flush", re.compile(r"\b(?:iptables\s+-F|nft\s+flush\s+ruleset|ufw\s+disable|netsh\s+advfirewall\s+set\s+allprofiles\s+state\s+off)\b", re.I)),
    ("process-mass-kill", re.compile(r"\b(?:kill\s+-9\s+-1|pkill\s+-9\b|killall\s+-9\b|taskkill\s+/f\s+/im)\b", re.I)),
    ("permission-lockout", re.compile(r"\bchmod\s+(?:-R\s+)?0{3,4}\s+/", re.I)),
    ("chown-root", re.compile(r"\bchown\s+-R\s+\S+\s+/(?:\s|$)", re.I)),
    ("docker-prune", re.compile(r"\bdocker\s+(?:system\s+prune|rm\s+-f|volume\s+rm)\b", re.I)),
    ("lab-destroy", re.compile(r"\b(?:lab|gym|winbox)\s+(?:stop|destroy|down|reset)\b", re.I)),
)


def destructive_pattern_matches(command: str) -> tuple[str, ...]:
    """Return the ids of destructive patterns matched by one command.

    Args:
        command: Shell command text.

    Returns:
        Matching pattern ids in declaration order; empty when none match.
    """
    text = " ".join(str(command or "").split())
    if not text:
        return ()
    return tuple(name for name, pattern in DESTRUCTIVE_PATTERNS if pattern.search(text))


def is_destructive_command(command: str) -> bool:
    """Return True when the command matches a destructive pattern."""
    return bool(destructive_pattern_matches(command))


def task_confirm_override(task_id: str = "", store: Any = None) -> bool | None:
    """Return the task launch override for confirm-destructive, if any.

    Args:
        task_id: Task identifier.
        store: Task store exposing ``launch_context``; defaults to the
            shared SQLite store.

    Returns:
        Explicit boolean override or None.
    """
    if not task_id:
        return None
    try:
        target = store
        if target is None:
            from modules.loop.stores import shared_store

            target = shared_store()
        context = target.launch_context(task_id) if hasattr(target, "launch_context") else {}
        value = context.get("confirm_destructive") if isinstance(context, dict) else None
        return value if isinstance(value, bool) else None
    except Exception:
        return None


def confirmation_required(command: str, task_id: str = "", store: Any = None) -> bool:
    """Return whether a command needs explicit confirmation from the operator.

    Args:
        command: Command about to execute.
        task_id: Owning task id (launch override lookup).
        store: Task store override for tests.

    Returns:
        True only for destructive commands with confirmation enabled.
    """
    if not is_destructive_command(command):
        return False
    override = task_confirm_override(task_id, store)
    if isinstance(override, bool):
        return override
    try:
        from modules import orchestrator_config

        return bool(orchestrator_config.confirm_destructive())
    except Exception:
        return True


def bypass_confirmation(command: str, task_id: str = "", store: Any = None) -> bool:
    """Return True when a destructive confirm gate should be skipped.

    Args:
        command: Command about to execute.
        task_id: Owning task id (required for the launch override).
        store: Task store override for tests.

    Returns:
        True when the command is destructive and confirmation is disabled.
    """
    return is_destructive_command(command) and not confirmation_required(command, task_id, store)


def catalogue() -> dict[str, Any]:
    """Return the pattern catalogue for operator surfaces."""
    return {
        "schema": DESTRUCTIVE_SCHEMA,
        "patterns": [{"id": name, "regex": pattern.pattern} for name, pattern in DESTRUCTIVE_PATTERNS],
    }


__all__ = [
    "DESTRUCTIVE_PATTERNS",
    "DESTRUCTIVE_SCHEMA",
    "bypass_confirmation",
    "catalogue",
    "confirmation_required",
    "destructive_pattern_matches",
    "is_destructive_command",
    "task_confirm_override",
]
