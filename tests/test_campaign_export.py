"""Unit tests for the campaign case-file renderers."""

from __future__ import annotations

import json

import pytest

from modules.campaign_export import render, render_json, render_markdown

ROWS = [
    {
        "ts": 10.0,
        "host": "10.0.0.5",
        "task_id": "t0001",
        "kind": "shell",
        "guard": "allow",
        "title": "root shell",
        "command": "id",
        "success": True,
    },
    {
        "ts": 20.0,
        "host": "10.0.0.6",
        "task_id": "t0002",
        "kind": "guard",
        "guard": "deny",
        "title": "blocked | piped",
        "command": "",
    },
    {
        "ts": 30.0,
        "host": "10.0.0.5",
        "task_id": "t0001",
        "kind": "deviation",
        "title": "deviation loop:t0001",
        "text": "planned=nmap -sV actual=nmap -sT",
    },
    {
        "ts": 40.0,
        "host": "10.0.0.5",
        "task_id": "t0001",
        "kind": "decision",
        "title": "bloodhound 10.0.0.5",
        "text": "credentialed target",
    },
]


def test_render_json_envelope():
    payload = json.loads(render_json(ROWS, filters={"host": "10.0.0.5"}, generated_at=100.0))
    assert payload["version"] == 1
    assert payload["generated_at"] == 100.0
    assert payload["filters"] == {"host": "10.0.0.5"}
    assert len(payload["events"]) == 4


def test_render_markdown_escapes_cells():
    body = render_markdown(ROWS, generated_at=0.0)
    assert "# Campaign case file" in body
    assert "root shell" in body
    assert "blocked \\| piped" in body
    assert "## Commands" in body
    assert "`id`" in body
    assert "## Narrative" in body
    assert "planned=nmap -sV actual=nmap -sT" in body
    assert "decision: bloodhound 10.0.0.5 (credentialed target)" in body
    assert "guard denied: blocked \\| piped" in body
    assert "shell on 10.0.0.5: root shell" in body


def test_render_rejects_unknown_format():
    assert render(ROWS, "json", generated_at=0.0)
    assert render(ROWS, "md", generated_at=0.0)
    with pytest.raises(ValueError):
        render(ROWS, "yaml")
