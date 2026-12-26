"""gym_registry YAML cache must not store content under a stale stat key."""

from __future__ import annotations

from pathlib import Path

from modules import gym_registry


def test_cache_skips_when_file_changes_between_stat_and_read(tmp_path, monkeypatch):
    target = tmp_path / "gym.yaml"
    target.write_text('{"id": "one", "scenario": "winbox"}', encoding="utf-8")
    monkeypatch.setattr(gym_registry, "_YAML_CACHE", {})
    original = Path.read_text

    def racing_read(self, *args, **kwargs):
        if self == target:
            text = original(self, *args, **kwargs)
            target.write_text('{"id": "two", "scenario": "winbox"}', encoding="utf-8")
            return text
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", racing_read)
    first = gym_registry._read_yaml(target)
    assert first["id"] == "one"
    assert gym_registry._YAML_CACHE == {}
    monkeypatch.setattr(Path, "read_text", original)
    second = gym_registry._read_yaml(target)
    assert second["id"] == "two"
    assert len(gym_registry._YAML_CACHE) == 1
    third = gym_registry._read_yaml(target)
    assert third["id"] == "two"


def test_cache_hit_avoids_rereading_unchanged_file(tmp_path, monkeypatch):
    target = tmp_path / "gym.yaml"
    target.write_text('{"id": "cached", "scenario": "winbox"}', encoding="utf-8")
    monkeypatch.setattr(gym_registry, "_YAML_CACHE", {})
    reads: list[int] = []
    original = Path.read_text

    def counting_read(self, *args, **kwargs):
        reads.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read)
    assert gym_registry._read_yaml(target)["id"] == "cached"
    assert gym_registry._read_yaml(target)["id"] == "cached"
    assert len(reads) == 1
