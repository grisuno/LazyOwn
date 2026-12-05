"""World-model state survives at-rest key rotation and unreadable failures."""

from __future__ import annotations

import os
from pathlib import Path

from modules import world_model


def _sessions(tmp_path: Path, monkeypatch) -> Path:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(world_model, "_SESSIONS_DIR", sessions)
    monkeypatch.delenv("LAZYOWN_MASTER_PASSWORD", raising=False)
    return sessions


def test_world_model_write_uses_the_stable_device_secret(tmp_path, monkeypatch):
    sessions = _sessions(tmp_path, monkeypatch)
    plain = sessions / "world_model.json"
    monkeypatch.setenv("LAZYOWN_MASTER_PASSWORD", "first")
    assert world_model.write_state_dict(plain, {"phase": "recon"})
    monkeypatch.setenv("LAZYOWN_MASTER_PASSWORD", "rotated")
    assert world_model.read_state_dict(plain) == {"phase": "recon"}
    assert (sessions / ".state_secret.bak").is_file()


def test_old_device_secret_is_tried_after_rotation(tmp_path, monkeypatch):
    sessions = _sessions(tmp_path, monkeypatch)
    plain = sessions / "world_model.json"
    assert world_model.write_state_dict(plain, {"phase": "recon"})
    secret = sessions / ".state_secret"
    secret.write_text("a" * 64, encoding="utf-8")
    os.chmod(secret, 0o600)

    assert world_model.read_state_dict(plain) == {"phase": "recon"}


def test_unreadable_state_is_archived_and_never_overwritten(tmp_path, monkeypatch):
    sessions = _sessions(tmp_path, monkeypatch)
    plain = sessions / "world_model.json"
    assert world_model.write_state_dict(plain, {"phase": "recon"})
    original = plain.read_bytes()
    (sessions / ".state_secret.bak").unlink()
    secret = sessions / ".state_secret"
    secret.write_text("b" * 64, encoding="utf-8")
    os.chmod(secret, 0o600)

    data, readable = world_model.read_state_dict_status(plain)
    assert data == {} and readable is False
    assert list((sessions / "archive").glob("world_model.json.unreadable.*"))

    model = world_model.WorldModel(plain)
    model.add_host("10.0.0.5")
    assert plain.read_bytes() == original


def test_write_state_dict_keeps_last_good_backup(tmp_path, monkeypatch):
    sessions = _sessions(tmp_path, monkeypatch)
    plain = sessions / "world_model.json"
    assert world_model.write_state_dict(plain, {"phase": "recon"})
    first = plain.read_bytes()
    assert world_model.write_state_dict(plain, {"phase": "enum"})
    assert (sessions / "world_model.json.bak").read_bytes() == first
