"""Code highlighting for loop activity records."""

from __future__ import annotations

from modules.code_highlight import decorate_record, render_html, script_payload


def test_script_payload_reads_data_and_aliases_language():
    record = {"kind": "script", "text": "print(1)", "data": {"lang": "sh", "script": "id"}}

    code, language = script_payload(record)

    assert code == "id"
    assert language == "bash"


def test_render_html_escapes_untrusted_source():
    rendered = render_html("name = '<script>alert(1)</script>'", "python")

    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_decorate_record_only_touches_script_rows():
    script = {"kind": "script", "data": {"lang": "python", "script": "print('hi')"}}
    other = {"kind": "tool", "text": "print('hi')"}

    decorated = decorate_record(dict(script))
    untouched = decorate_record(dict(other))

    assert decorated["html"]
    assert decorated["lang"] == "python"
    assert "html" not in untouched


def test_loop_console_log_highlights_fenced_code():
    from pathlib import Path

    source = Path("static/js/loop_console/live.js").read_text(encoding="utf-8")
    assert "function highlightCode" in source
    assert "function flushLogCode" in source
    assert "loop-log-code" in source
    assert "logCodeLang" in source

def test_loop_console_script_fallback_highlights_untrusted_code():
    from pathlib import Path

    source = Path("static/js/loop_console/live.js").read_text(encoding="utf-8")
    assert "codeEl.innerHTML = highlightCode(codeText);" in source
    assert "out += esc(token)" in source
