"""Parser tolerates prose, fences, and markdown tool-call lines."""

from __future__ import annotations

from modules.loop.tool_protocol import parse_tool_call


def test_bare_json():
    assert parse_tool_call('{"tool": "add_intent", "args": {"summary": "x"}}') == {
        "tool": "add_intent",
        "args": {"summary": "x"},
    }


def test_prose_around_json_is_scanned():
    reply = 'I will inspect the graph first.\n{"tool": "graph_overview", "args": {}}\nThen plan.'
    assert parse_tool_call(reply)["tool"] == "graph_overview"


def test_fenced_json():
    reply = '```json\n{"tool": "list_facts", "args": {"limit": 5}}\n```'
    assert parse_tool_call(reply)["args"] == {"limit": 5}


def test_markdown_tool_call_line():
    reply = "**Tool Call: `get_situation`**\n```json\n{}\n```"
    assert parse_tool_call(reply)["tool"] == "get_situation"


def test_allowed_filter_rejects_unknown_tool():
    assert parse_tool_call('{"tool": "rm_rf", "args": {}}', allowed={"add_intent"}) is None


def test_nested_tool_call_object():
    reply = '{"tool_call": {"name": "todo_read", "arguments": {}}}'
    assert parse_tool_call(reply)["tool"] == "todo_read"


def test_xml_function_call():
    reply = '<tool_call>\n<function=graph_overview>\n</function>\n</tool_call>'
    assert parse_tool_call(reply)["tool"] == "graph_overview"
