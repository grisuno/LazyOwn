"""Goal ambiguity gate ported from ARTEX (idea only, LazyOwn-native).

A goal must name a concrete target and carry a testable objective before the
loop spends tokens. The literal marker ``[targetless]`` opts out for pure
analysis tasks. The gate is enabled by payload ``loop_goal_gate`` or env
``LAZYOWN_GOAL_GATE`` so legacy callers keep working until opted in.
"""

from __future__ import annotations

import os
import re
from typing import Any

MIN_GOAL_CHARS = 80
TARGETLESS_MARKER = "[targetless]"
ENV_GOAL_GATE = "LAZYOWN_GOAL_GATE"

_URL_RE = re.compile(r"(?i)\bhttps?://\S+")
_DOMAIN_RE = re.compile(r"(?i)\b[a-z0-9][a-z0-9-]{1,61}\.[a-z]{2,}(?::[0-9]+)?(?:/\S*)?\b")
_IPV4_RE = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}(?::\d+)?\b")
_LOCALHOST_RE = re.compile(r"(?i)\blocalhost:[0-9]+\b")
_PATH_RE = re.compile(r"(?i)(^|\s)/[a-z0-9_-]+(/[a-z0-9_.-]+)+")


def enabled(payload: dict[str, Any] | None = None) -> bool:
    """Return whether the goal gate is enabled by env or payload."""
    raw = str(os.environ.get(ENV_GOAL_GATE, "") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    try:
        if payload is None:
            from core.config import load_payload

            payload = load_payload() or {}
        return bool((payload or {}).get("loop_goal_gate", False))
    except Exception:
        return False


def has_target(goal: str) -> bool:
    """Return whether the goal names a URL, domain, IP, localhost port or path."""
    text = str(goal or "")
    return any(
        pattern.search(text)
        for pattern in (_URL_RE, _DOMAIN_RE, _IPV4_RE, _LOCALHOST_RE, _PATH_RE)
    )


def validate(goal: str, *, enabled: bool = True) -> str:
    """Return a descriptive refusal, or empty string when the goal is usable.

    Args:
        goal: Task goal text.
        enabled: When False validation is skipped.

    Returns:
        Error text when rejected, otherwise empty.
    """
    if not enabled:
        return ""
    text = str(goal or "").strip()
    if TARGETLESS_MARKER in text.lower():
        return ""
    if len(text) < MIN_GOAL_CHARS:
        return (
            f"goal is too short to carry a testable objective (min {MIN_GOAL_CHARS} chars): "
            "name the target and what counts as success; add [targetless] only for target-less analysis"
        )
    if not has_target(text):
        return (
            "goal names no target: include the URL/host/IP/path under test (or [targetless] "
            "for target-less analysis) so workers cannot be dispatched against an unrelated asset"
        )
    return ""


def check(goal: str, *, payload: dict[str, Any] | None = None) -> None:
    """Raise ``ValueError`` when the gate is active and the goal is rejected."""
    refusal = validate(goal, enabled=enabled(payload))
    if refusal:
        raise ValueError(refusal)


__all__ = ["ENV_GOAL_GATE", "MIN_GOAL_CHARS", "TARGETLESS_MARKER", "check", "enabled", "has_target", "validate"]
