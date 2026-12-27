"""Output-language directive for auto-loop user-facing text.

Internal reasoning prompts stay English; the selected output language is a
small code-fixed directive appended to planner and worker prompt context.
"""

from __future__ import annotations

import os

LANGUAGES: dict[str, str] = {
    "en": "English",
    "es": "Spanish",
    "ko": "Korean",
    "zh": "Chinese",
    "ja": "Japanese",
}
DEFAULT_LANGUAGE = "en"


def language() -> str:
    """Return the configured output language code."""
    raw = str(os.environ.get("LAZY_OUTPUT_LANGUAGE", "") or "").strip().lower()
    if raw in LANGUAGES:
        return raw
    try:
        from modules.loop import settings

        stored = str(settings.get_value("output_language", "") or "").strip().lower()
        if stored in LANGUAGES:
            return stored
    except Exception:
        pass
    try:
        from modules import orchestrator_config

        cfg = orchestrator_config.loop_intel_config("output_language") or {}
        candidate = str(cfg.get("language") or cfg.get("code") or "").strip().lower()
        if candidate in LANGUAGES:
            return candidate
    except Exception:
        pass
    return DEFAULT_LANGUAGE


def directive(code: str | None = None) -> str:
    """Return the code-fixed output-language directive (empty for English)."""
    key = str(code or language()).strip().lower()
    name = LANGUAGES.get(key)
    if not name or key == DEFAULT_LANGUAGE:
        return ""
    return (
        f"Output language: write all user-facing summaries, findings and reports in {name}. "
        "Keep code, commands, identifiers, tool names and structured field keys unchanged; "
        "do not translate evidence verbatim."
    )


__all__ = ["DEFAULT_LANGUAGE", "LANGUAGES", "directive", "language"]
