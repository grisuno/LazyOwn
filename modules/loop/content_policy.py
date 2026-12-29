"""Target-derived prompt content policy: control stripping plus untrusted fence.

Every string that originates from a target (banners, world-model notes,
scan output, page text, tool results) passes through this policy before it
reaches a model prompt. Structural controls are enforced: C0/C1 control
characters, bidi overrides and zero-width characters are removed and the
payload is wrapped in a fresh-nonce UNTRUSTED_DATA fence with the
code-owned short tail. The heuristic taint scan contributes a warning line
(never a silent rewrite) when it detects agent-directed text.
"""

from __future__ import annotations

import re
from typing import Any

DEFAULT_LABEL = "target_data"
_CONTROL_RE = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x16\x17-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
)


def _config() -> dict[str, Any]:
    """Return merged content-policy settings with enforce defaults."""
    defaults = {"enabled": True, "mode": "enforce"}
    try:
        from modules import orchestrator_config

        defaults.update(orchestrator_config.loop_intel_config("content_policy") or {})
    except Exception:
        pass
    defaults["enabled"] = bool(defaults.get("enabled", True))
    mode = str(defaults.get("mode", "enforce") or "enforce").lower()
    defaults["mode"] = mode if mode in ("enforce", "warn", "off") else "enforce"
    return defaults


def enabled() -> bool:
    """Return whether the content policy is active."""
    cfg = _config()
    return bool(cfg.get("enabled", True)) and cfg.get("mode") != "off"


def strip_control(text: Any) -> str:
    """Remove control, bidi and zero-width characters from target text."""
    return _CONTROL_RE.sub("", str(text or ""))


def assess(text: Any) -> dict[str, Any]:
    """Return a policy assessment for one untrusted string.

    Args:
        text: Raw target-derived text.

    Returns:
        Mapping with ``enabled``, ``mode``, ``controls_removed`` and
        ``taint_signals`` (signal ids from :mod:`modules.lazy_taint`).
    """
    raw = str(text or "")
    cleaned = strip_control(raw)
    signals: list[str] = []
    try:
        from modules.lazy_taint import scan_text

        signals = [signal.signal_id for signal in scan_text(cleaned)]
    except Exception:
        signals = []
    return {
        "enabled": enabled(),
        "mode": _config().get("mode", "enforce"),
        "controls_removed": len(raw) - len(cleaned),
        "taint_signals": signals,
    }


def sanitize(text: Any, label: str = DEFAULT_LABEL) -> str:
    """Sanitize and fence one target-derived prompt fragment.

    Args:
        text: Raw target-derived text.
        label: Short surface label used in the fence marker.

    Returns:
        The control-cleaned, nonce-fenced block with the code-owned short
        tail and (when detected) a heuristic taint warning line. Disabled
        policy returns the original text unchanged; empty input returns
        an empty string.
    """
    raw = str(text or "")
    if not raw.strip():
        return ""
    cfg = _config()
    if not cfg.get("enabled", True) or cfg.get("mode") == "off":
        return raw
    cleaned = strip_control(raw)
    try:
        from modules.lazy_taint import taint_note

        note = taint_note(cleaned)
    except Exception:
        note = ""
    try:
        from modules.loop.boundary import SHORT_TAIL, fence

        body = fence(str(label or DEFAULT_LABEL)[:40], cleaned)
    except Exception:
        body = cleaned
        SHORT_TAIL = ""
    parts = [part for part in (note, body, SHORT_TAIL if body else "") if part]
    return "\n".join(parts)


def fence_if_enabled(text: Any, label: str = DEFAULT_LABEL, fallback: Any = None) -> str:
    """Sanitize when the policy is on, else delegate to *fallback*.

    Args:
        text: Raw target-derived text.
        label: Fence label.
        fallback: Optional callable ``(label, text) -> str`` used when the
            policy is disabled.

    Returns:
        The policy-sanitized block or the fallback result.
    """
    if enabled():
        return sanitize(text, label)
    if callable(fallback):
        return str(fallback(label, str(text or "")) or "")
    return str(text or "")


__all__ = [
    "DEFAULT_LABEL",
    "assess",
    "enabled",
    "fence_if_enabled",
    "sanitize",
    "strip_control",
]
