"""Tests for the salted scrypt key-encryption key in the C2 keyring."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from core import c2_keyring as keyring


@pytest.fixture(autouse=True)
def _master_password(monkeypatch):
    monkeypatch.setenv("LAZYOWN_MASTER_PASSWORD", "correct horse battery staple")


def _archive_rows(sessions_dir: Path) -> list:
    connection = keyring._connect(str(sessions_dir))
    try:
        return connection.execute(
            "SELECT key_id, ciphertext FROM c2_keyring ORDER BY rowid"
        ).fetchall()
    finally:
        connection.close()


def test_scrypt_salt_file_created_0600(tmp_path):
    keyring.remember_key(os.urandom(32), str(tmp_path))

    salt_path = tmp_path / keyring.SCRYPT_SALT_FILENAME
    assert salt_path.is_file()
    assert stat.S_IMODE(salt_path.stat().st_mode) == 0o600
    assert len(salt_path.read_bytes()) == keyring.SCRYPT_SALT_BYTES


def test_key_archived_with_new_kdf_is_readable(tmp_path):
    raw = os.urandom(32)
    keyring.remember_key(raw, str(tmp_path))

    keys = keyring.candidate_keys(None, str(tmp_path))

    assert raw in keys
    rows = _archive_rows(tmp_path)
    vaults = keyring._vault_keys(str(tmp_path))
    opened, source = keyring._open_key_with(str(rows[0]["ciphertext"]), vaults)
    assert opened == raw
    assert source == "scrypt"


def test_legacy_sha256_sealed_row_is_rejected(tmp_path):
    """A row sealed with a retired fast-hash vault key fails closed."""
    raw = os.urandom(32)
    retired_vault = os.urandom(32)
    sealed = keyring._seal_key(raw, retired_vault)
    with keyring._lock:
        connection = keyring._connect(str(tmp_path))
        try:
            connection.execute(
                "INSERT INTO c2_keyring (key_id, ciphertext) VALUES (?, ?)",
                (keyring.key_id(raw), sealed),
            )
            connection.commit()
        finally:
            connection.close()

    keys = keyring.candidate_keys(None, str(tmp_path))

    assert raw not in keys
    rows = _archive_rows(tmp_path)
    vaults = keyring._vault_keys(str(tmp_path))
    opened, source = keyring._open_key_with(str(rows[0]["ciphertext"]), vaults)
    assert opened is None
    assert source is None
    assert [name for name, _key in vaults] == ["scrypt"]


def test_client_pin_survives_reseal(tmp_path):
    raw = os.urandom(32)
    keyring.remember_client_key("beacon-1", raw, str(tmp_path))

    assert keyring.client_key("beacon-1", str(tmp_path)) == raw
    keyring.candidate_keys(None, str(tmp_path))
    assert keyring.client_key("beacon-1", str(tmp_path)) == raw

    keyring.forget_client_key("beacon-1", str(tmp_path))
    assert keyring.client_key("beacon-1", str(tmp_path)) is None


def test_candidate_keys_keeps_current_key(tmp_path):
    current = os.urandom(32)
    archived = os.urandom(32)
    keyring.remember_key(archived, str(tmp_path))
    keyring.remember_key(current, str(tmp_path))

    keys = keyring.candidate_keys(current, str(tmp_path))

    assert keys[0] == current
    assert current in keys
    assert archived in keys
    assert len(keys) == len(set(keys))
