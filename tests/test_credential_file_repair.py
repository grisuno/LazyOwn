"""Credentials file repair after AES key rotation."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from core import credential_vault as cv


def test_orphaned_sealed_lines_are_removed_and_file_rewritten(tmp_path: Path) -> None:
    old_key = b"a" * 32
    current_key = b"b" * 32
    orphan = cv.seal_value("Secret123", key=old_key)
    path = tmp_path / "credentials.txt"
    path.write_text(f"Administrator:{orphan}\nuser:plainpass\n", encoding="utf-8")

    with patch.object(cv, "_get_aes_key", return_value=current_key):
        entries, dropped = cv.read_credentials_file(path)

    assert entries == [("user", "plainpass")]
    assert dropped == ["Administrator"]
    assert path.read_text(encoding="utf-8") == "user:plainpass\n"


def test_decryptable_sealed_lines_are_preserved_verbatim(tmp_path: Path) -> None:
    current_key = b"b" * 32
    sealed = cv.seal_value("Secret123", key=current_key)
    path = tmp_path / "credentials.txt"
    original = f"Administrator:{sealed}\nuser:plainpass\n"
    path.write_text(original, encoding="utf-8")

    with patch.object(cv, "_get_aes_key", return_value=current_key):
        entries, dropped = cv.read_credentials_file(path)

    assert entries == [("Administrator", "Secret123"), ("user", "plainpass")]
    assert dropped == []
    assert path.read_text(encoding="utf-8") == original


def test_is_sealed_value_distinguishes_plaintext(tmp_path: Path) -> None:
    sealed = cv.seal_value("Secret123", key=b"a" * 32)
    assert cv.is_sealed_value(sealed)
    assert not cv.is_sealed_value("plainpass")
    assert not cv.is_sealed_value("")
