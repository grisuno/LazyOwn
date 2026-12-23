"""Syntax highlighting for code-bearing loop activity records.

The loop stores plain-text activity rows. The CLI renders them through
Rich's :class:`rich.syntax.Syntax`; the Flask Loop Console needs HTML, so
this module turns a ``script`` record's payload into Pygments spans the
live feed can inject. Pygments output escapes the source, so untrusted
model code can never become markup.
"""

from __future__ import annotations

import html
from typing import Any

MAX_CODE_CHARS = 20000

_LANG_ALIASES = {
    "py": "python",
    "sh": "bash",
    "shell": "bash",
    "ps1": "powershell",
    "ps": "powershell",
    "js": "javascript",
    "yml": "yaml",
}


def script_payload(record: dict[str, Any]) -> tuple[str, str]:
    """Return the ``(code, language)`` carried by one activity record.

    Args:
        record: Activity record from the loop JSONL stream.

    Returns:
        The script text and a Pygments lexer name; both empty/defaulted
        when the record carries no code.
    """
    data = record.get("data")
    data = data if isinstance(data, dict) else {}
    code = str(data.get("script", "") or "")
    if not code and str(record.get("kind", "")) == "script":
        code = str(record.get("text", "") or "")
    language = str(data.get("lang", "") or "python").strip().lower() or "python"
    return code[:MAX_CODE_CHARS], _LANG_ALIASES.get(language, language)


def render_html(code: str, language: str = "python") -> str:
    """Return Pygments-highlighted HTML for one code block.

    Args:
        code: Source text (untrusted model output).
        language: Pygments lexer name.

    Returns:
        Escaped HTML with token spans, or the escaped source when
        Pygments is unavailable.
    """
    text = str(code or "")[:MAX_CODE_CHARS]
    if not text:
        return ""
    try:
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import get_lexer_by_name

        lexer = get_lexer_by_name(language or "text")
        return highlight(text, lexer, HtmlFormatter(nowrap=True))
    except Exception:
        return html.escape(text)


def print_syntax(code: str, language: str = "python", title: str = "") -> None:
    """Print one highlighted code block to the operator terminal.

    Args:
        code: Source text to render.
        language: Pygments lexer name.
        title: Optional header line.
    """
    text = str(code or "")[:MAX_CODE_CHARS]
    if not text.strip():
        return
    try:
        from rich.syntax import Syntax

        from core.safe_console import get_console

        console = get_console()
        if not console.is_terminal:
            if title:
                print(title)
            print(f"```{language or 'text'}\n{text}\n```")
            return
        if title:
            console.print(title, markup=False, highlight=False)
        console.print(Syntax(text, language or "text", theme="monokai", line_numbers=True, word_wrap=True))
    except Exception:
        if title:
            print(title)
        print(f"```{language or 'text'}\n{text}\n```")


def decorate_record(record: dict[str, Any]) -> dict[str, Any]:
    """Attach rendered ``html`` to a script activity record.

    Args:
        record: Activity record mapping.

    Returns:
        The same mapping (mutated) with an ``html`` key for ``script``
        rows that carry code; every other record is returned untouched.
    """
    if str(record.get("kind", "")) != "script":
        return record
    code, language = script_payload(record)
    if not code.strip():
        return record
    record["html"] = render_html(code, language)
    record["lang"] = language
    return record


__all__ = ["MAX_CODE_CHARS", "decorate_record", "print_syntax", "render_html", "script_payload"]
