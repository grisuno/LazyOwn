"""Contract tests for the persistent cmd2 history resolver and reader."""

from __future__ import annotations

import json
import lzma
from pathlib import Path

from core.history import HISTORY_FILENAME, history_path, read_history


def _cmd2_history_file(path: Path, commands: list[str]) -> Path:
    """Write a cmd2-format (lzma-compressed JSON) history file."""
    document = {
        "history_version": "4.0.0",
        "history_items": [{"statement": {"raw": command}} for command in commands],
    }
    path.write_bytes(lzma.compress(json.dumps(document).encode("utf-8")))
    return path


class TestHistoryPath:
    """BDD: the history belongs to the operator, not to the checkout."""

    def test_default_lives_in_user_data_dir(self, monkeypatch):
        monkeypatch.delenv("LAZYOWN_HISTORY_FILE", raising=False)
        monkeypatch.setenv("XDG_DATA_HOME", "/tmp/xdg-data")
        assert history_path() == f"/tmp/xdg-data/lazyown/{HISTORY_FILENAME}"

    def test_default_falls_back_to_home_share(self, monkeypatch):
        monkeypatch.delenv("LAZYOWN_HISTORY_FILE", raising=False)
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        monkeypatch.setenv("HOME", "/home/operator")
        assert history_path() == f"/home/operator/.local/share/lazyown/{HISTORY_FILENAME}"

    def test_env_override_wins(self, monkeypatch):
        monkeypatch.setenv("LAZYOWN_HISTORY_FILE", "/tmp/custom/history.dat")
        assert history_path() == "/tmp/custom/history.dat"

    def test_empty_env_disables_persistence(self, monkeypatch):
        monkeypatch.setenv("LAZYOWN_HISTORY_FILE", "")
        assert history_path() is None

    def test_repo_relative_default_is_gone(self, monkeypatch):
        monkeypatch.delenv("LAZYOWN_HISTORY_FILE", raising=False)
        resolved = history_path()
        assert resolved is not None
        assert not resolved.startswith(".")


class TestReadHistory:
    """BDD: commands are read from the compressed cmd2 format."""

    def test_round_trip(self, tmp_path):
        path = _cmd2_history_file(tmp_path / "h.dat", ["assign rhost 10.0.0.5", "nmap"])
        assert read_history(path) == ["assign rhost 10.0.0.5", "nmap"]

    def test_max_entries_keeps_the_tail(self, tmp_path):
        path = _cmd2_history_file(tmp_path / "h.dat", [f"cmd{i}" for i in range(10)])
        assert read_history(path, max_entries=3) == ["cmd7", "cmd8", "cmd9"]

    def test_missing_file_is_empty(self, tmp_path):
        assert read_history(tmp_path / "absent.dat") == []
        assert read_history(None) == []

    def test_empty_file_is_empty(self, tmp_path):
        path = tmp_path / "empty.dat"
        path.write_bytes(b"")
        assert read_history(path) == []

    def test_garbage_degrades_to_empty(self, tmp_path):
        path = tmp_path / "junk.dat"
        path.write_bytes(b"\x00\x01not-history\xff")
        assert read_history(path) == []

    def test_plain_json_fallback(self, tmp_path):
        path = tmp_path / "plain.dat"
        path.write_text(json.dumps({"history_items": [{"statement": {"raw": "whoami"}}]}))
        assert read_history(path) == ["whoami"]

    def test_blank_commands_are_skipped(self, tmp_path):
        path = _cmd2_history_file(tmp_path / "h.dat", ["", "  ", "id"])
        assert read_history(path) == ["id"]
