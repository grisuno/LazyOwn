"""Text hardening: HTML escaping, emoji detection and secret redaction.

Pure string operations with no I/O: HTML contexts get escaped values,
emoji codepoints are detectable and enumerable, and credential-like
patterns are masked before persistence or display.
"""

from __future__ import annotations

import html
import re

_EMOJI_RANGES: tuple[tuple[int, int], ...] = (
    (0x1F600, 0x1F64F),
    (0x1F300, 0x1F5FF),
    (0x1F680, 0x1F6FF),
    (0x1F700, 0x1F77F),
    (0x1F780, 0x1F7FF),
    (0x1F800, 0x1F8FF),
    (0x1F900, 0x1F9FF),
    (0x1FA70, 0x1FAFF),
    (0x2600, 0x26FF),
    (0x2700, 0x27BF),
    (0x2B00, 0x2BFF),
    (0xFE00, 0xFE0F),
    (0x200D, 0x200D),
)

_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(smbpass\s+)([^\s;]{1,128})"),
    re.compile(r"(?i)(password\s*[=:]\s*['\"]?)([^'\"\s;]{1,128})"),
    re.compile(r"(?i)(passwd\s*[=:]\s*['\"]?)([^'\"\s;]{1,128})"),
    re.compile(r"(?i)(pwd\s*[=:]\s*['\"]?)([^'\"\s;]{1,128})"),
    re.compile(r"(?i)(api[_-]?key\s*[=:]\s*['\"]?)([\w\-.]{8,})(['\"]?)"),
    re.compile(r"(?i)((?:GROQ|OPENAI|DEEPSEEK|ANTHROPIC)[_A-Z]*KEY\s*=\s*['\"]?)([^'\"\s]{8,})"),
    re.compile(r"glpat-[A-Za-z0-9\-_]{8,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[bpa]-[A-Za-z0-9\-]{8,}"),
    re.compile(r"gsk_[A-Za-z0-9]+"),
    re.compile(r"sk-[A-Za-z0-9\-_]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"gho_[A-Za-z0-9]{8,}"),
    re.compile(r"(?i)(bearer\s+)([A-Za-z0-9\-._~+/]{8,})"),
    re.compile(r"https?://[^/\s]*:[^@/\s]+@[^\s]+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)

_COMMAND_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"gsk_[A-Za-z0-9]{10,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{10,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|password|passwd|secret)(['\"]?\s*[:=]\s*['\"]?)([^\s'\"]{6,})"),
)

_CREDENTIAL_BLOB_RE = re.compile(r"([A-Za-z0-9._-]{2,32}):([A-Za-z0-9+/=]{64,})(?=\s|'|$)")
_UNTRUSTED_CONTROL_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\U000e0000-\U000e007f]+"
)
_WHITESPACE_RE = re.compile(r"\s+")


def sanitize_untrusted_text(value: object, limit: int = 240) -> str:
    """Return one bounded single-line string safe for prompt context.

    Strips C0/C1 controls, bidi overrides, zero-width characters and
    Unicode tag characters, neutralises backticks, collapses whitespace and
    truncates to ``limit`` characters while preserving ordinary Unicode.

    Args:
        value: Untrusted value (target banner, note, service name, ...).
        limit: Maximum characters returned.

    Returns:
        Sanitized single-line text.
    """
    text = _UNTRUSTED_CONTROL_RE.sub(" ", str(value if value is not None else ""))
    text = text.replace("`", "'")
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text[: max(0, int(limit))]


def escape_html_content(value: str) -> str:
    """Escape HTML special characters to prevent XSS.

    Args:
        value: Raw string that may contain HTML.

    Returns:
        HTML-escaped string safe for insertion into HTML context.
    """
    return html.escape(str(value), quote=True)


def escape_powershell_single_quoted(value: str) -> str:
    """Escape a value for embedding in a PowerShell single-quoted string.

    Args:
        value: Raw value that may contain quotes or metacharacters.

    Returns:
        Value safe to embed between single quotes in PowerShell.
    """
    return str(value).replace("'", "''")


def _is_emoji_codepoint(code: int) -> bool:
    """Return True when ``code`` falls in a known emoji interval."""
    for start, end in _EMOJI_RANGES:
        if start <= code <= end:
            return True
    return False


def contains_emoji(text: str) -> bool:
    """Return True when ``text`` carries any emoji codepoint.

    Args:
        text: Text to inspect.

    Returns:
        True on first emoji hit; linear scan, no regex.
    """
    for char in text or "":
        if _is_emoji_codepoint(ord(char)):
            return True
    return False


def iter_emoji_spans(text: str) -> list[tuple[int, str]]:
    """Return ``(offset, char)`` for every emoji char in ``text``.

    Args:
        text: Text to inspect.

    Returns:
        List of offset/character pairs in encounter order.
    """
    spans: list[tuple[int, str]] = []
    for offset, char in enumerate(text or ""):
        if _is_emoji_codepoint(ord(char)):
            spans.append((offset, char))
    return spans


def redact_text(text: str) -> str:
    """Mask credential-like patterns before persistence or display.

    Args:
        text: Raw text that may embed secrets.

    Returns:
        Text with secrets replaced by ``***`` markers.
    """
    cleaned = str(text or "")

    def _mask(match: re.Match) -> str:
        groups = match.groups()
        if len(groups) >= 2 and groups[0] and groups[-1] is not None:
            return f"{groups[0]}***{groups[-1] if len(groups) > 2 else ''}"
        return "***"

    for pattern in _REDACT_PATTERNS:
        cleaned = pattern.sub("***" if pattern.groups == 0 else _mask, cleaned)
    return cleaned


def redact_secrets(text: str) -> str:
    """Mask API keys and credentials embedded in a command line.

    Args:
        text: Command line or log message that may embed secrets.

    Returns:
        The text with recognized secret values replaced by ``***`` so
        neither the operator console nor the event log stores them.
    """
    value = str(text or "")
    if not value:
        return value
    redacted = value
    for pattern in _COMMAND_SECRET_PATTERNS[:3]:
        redacted = pattern.sub("***", redacted)
    redacted = _COMMAND_SECRET_PATTERNS[3].sub(lambda m: f"{m.group(1)}{m.group(2)}***", redacted)
    redacted = _CREDENTIAL_BLOB_RE.sub(lambda m: f"{m.group(1)}:***[redacted {len(m.group(2))} chars]", redacted)
    return redacted


def redact_command_line(text: str) -> str:
    """Mask credentials in CLI forms for cold copies of command lines.

    Composes :func:`redact_secrets` and :func:`redact_text`, then masks the
    tool-auth forms no generic pattern covers: ``-u user:pass`` pairs and
    ``-p pass`` password flags (netexec/ssh/psql style). Only for
    persistence or audit surfaces where over-masking is the safe failure.

    Args:
        text: Command line or captured output.

    Returns:
        Text with secret values replaced by ``***`` markers.
    """
    value = redact_secrets(redact_text(str(text or "")))
    value = re.sub(r"(?i)(\s-u\s+['\"]?)([\w.\-\\/@$]{1,64}):([^\s'\"]{1,128})", r"\1\2:***", value)
    value = re.sub(r"(?i)(\s-p\s+['\"]?)([^\s'\"]{6,})", r"\1***", value)
    return value


__all__ = [
    "sanitize_untrusted_text",
    "contains_emoji",
    "escape_html_content",
    "escape_powershell_single_quoted",
    "iter_emoji_spans",
    "redact_command_line",
    "redact_secrets",
    "redact_text",
]
