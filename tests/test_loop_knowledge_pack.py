"""Offline knowledge pack lookup contracts."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from modules.loop import knowledge_pack


def test_exact_identifier_ranks_first():
    payload = knowledge_pack.lookup("attack", "T1190")
    assert payload["source"] == "attack"
    assert payload["entries"]
    assert payload["entries"][0]["id"] == "T1190"
    assert payload["entries"][0]["name"]


def test_keyword_query_matches_name_or_description():
    payload = knowledge_pack.lookup("cwe", "sql injection", limit=3)
    assert 1 <= payload["count"] <= 3
    joined = json.dumps(payload["entries"]).lower()
    assert "sql" in joined


def test_unknown_source_and_empty_query_are_rejected():
    with pytest.raises(ValueError):
        knowledge_pack.lookup("nope", "x")
    with pytest.raises(ValueError):
        knowledge_pack.lookup("attack", "   ")


def test_limit_is_clamped_and_entries_are_compact():
    payload = knowledge_pack.lookup("wstg", "authentication", limit=999)
    assert payload["count"] <= knowledge_pack.MAX_LIMIT
    for entry in payload["entries"]:
        assert len(entry["description"]) <= knowledge_pack.DESCRIPTION_CHARS
        assert set(entry) == {"id", "name", "category", "url", "description", "truncated"}


def test_source_titles_reads_the_pack_metadata():
    titles = knowledge_pack.source_titles()
    assert titles.get("attack")
    assert titles.get("cwe")


def test_lookup_runs_without_network(monkeypatch):
    import socket

    def _blocked(*_args, **_kwargs):
        raise AssertionError("knowledge lookup must not use the network")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    assert knowledge_pack.lookup("attack", "data obfuscation")["entries"]


def test_module_import_is_side_effect_free():
    result = subprocess.run(
        [sys.executable, "-c", "from modules.loop import knowledge_pack; print('ok')"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "ok"
