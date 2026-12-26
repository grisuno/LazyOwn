"""Cross-campaign episode-memory contracts."""

from __future__ import annotations

import pytest

from modules.loop import episode_memory, paths


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    return tmp_path


def test_capture_episode_scrubs_targets_and_persists(isolated_store, monkeypatch):
    monkeypatch.setattr(
        episode_memory,
        "fingerprint_for",
        lambda task_id="", record=None: "gym_edr:abc123",
    )
    monkeypatch.setattr(
        episode_memory,
        "_distilled_steps",
        lambda task_id, sessions_dir=None: ["nmap -sV {target}", "smbclient -L //{target}"],
    )
    row = episode_memory.capture_episode(
        "t1",
        record={"goal": "own 10.0.0.5 via smb", "status": "done"},
    )
    assert row is not None
    assert row["fingerprint"] == "gym_edr:abc123"
    assert "10.0.0.5" not in row["goal"]
    assert row["verified"] is True
    assert episode_memory.episode_path().stat().st_mode & 0o777 == 0o600


def test_recall_requires_verified_outcome_and_is_fenced(isolated_store, monkeypatch):
    monkeypatch.setattr(episode_memory, "fingerprint_for", lambda task_id="", record=None: "fp-1")
    monkeypatch.setattr(episode_memory, "_distilled_steps", lambda task_id, sessions_dir=None: ["nmap -sV {target}"])
    episode_memory.capture_episode("t1", record={"goal": "scan host", "status": "failed"})
    assert episode_memory.recall("t1", goal="scan host") == []
    episode_memory.capture_episode("t2", record={"goal": "scan host", "status": "done"})
    rows = episode_memory.recall("t2", goal="scan host")
    assert rows and rows[0]["verified"] is True
    block = episode_memory.prompt_block("t2", goal="scan host")
    assert "UNTRUSTED_DATA-episode_memory" in block
    assert "scan host" in block


def test_episode_cap_drops_oldest(isolated_store, monkeypatch):
    monkeypatch.setattr(episode_memory, "fingerprint_for", lambda task_id="", record=None: "fp-2")
    monkeypatch.setattr(episode_memory, "_distilled_steps", lambda task_id, sessions_dir=None: [])
    monkeypatch.setattr(
        episode_memory,
        "_config",
        lambda: {"enabled": True, "recall": True, "max_episodes": 2, "recall_limit": 3},
    )
    for idx in range(4):
        episode_memory.capture_episode(f"t{idx}", record={"goal": f"goal {idx}", "status": "done"})
    rows = episode_memory.episodes_for("fp-2")
    assert len(rows) == 2
    assert rows[-1]["task_id"] == "t3"
