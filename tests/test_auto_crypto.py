"""Tests for cli.auto_crypto — automatic session data encryption.

Covers:
    - AutoCryptoConfig defaults and overrides
    - AutoCryptoEngine construction
    - Salt generation and key derivation
    - Encrypt/decrypt round-trip
    - is_encrypted detection
    - Graceful no-op when password provider returns None
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def crypto_module():
    from cli.auto_crypto import AutoCryptoConfig, AutoCryptoEngine

    return AutoCryptoConfig, AutoCryptoEngine


@pytest.fixture
def tmp_sessions():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


class TestAutoCryptoConfig:
    def test_default_config(self, crypto_module):
        AutoCryptoConfig = crypto_module[0]
        cfg = AutoCryptoConfig()
        assert cfg.sessions_dir == "sessions"
        assert cfg.auto_enabled is True
        assert len(cfg.protect_globs) > 0
        assert "credentials_*.txt" in cfg.protect_globs

    def test_custom_config(self, crypto_module):
        AutoCryptoConfig = crypto_module[0]
        cfg = AutoCryptoConfig(
            sessions_dir="/tmp/test",
            auto_enabled=False,
            protect_globs=["secrets.txt"],
        )
        assert cfg.sessions_dir == "/tmp/test"
        assert cfg.auto_enabled is False
        assert cfg.protect_globs == ["secrets.txt"]


class TestAutoCryptoEngine:
    def test_disabled_engine_is_noop(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        cfg = AutoCryptoConfig(
            sessions_dir=str(tmp_sessions),
            auto_enabled=False,
        )
        engine = AutoCryptoEngine(cfg)
        assert engine.enabled is False
        assert engine.encrypt_session() is False
        assert engine.decrypt_session() is False

    def test_no_password_provider_returns_false(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        cfg = AutoCryptoConfig(
            sessions_dir=str(tmp_sessions),
            auto_enabled=True,
            password_provider=None,
        )
        engine = AutoCryptoEngine(cfg)
        result = engine.encrypt_session()
        assert result is False

    def test_empty_directory_is_not_encrypted(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        cfg = AutoCryptoConfig(
            sessions_dir=str(tmp_sessions),
            auto_enabled=True,
        )
        engine = AutoCryptoEngine(cfg)
        assert engine.is_encrypted is False

    def test_encrypt_decrypt_roundtrip(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        password = "test-password-123"
        cfg = AutoCryptoConfig(
            sessions_dir=str(tmp_sessions),
            auto_enabled=True,
            password_provider=lambda: password,
        )
        engine = AutoCryptoEngine(cfg)

        secret_file = tmp_sessions / "credentials_test.txt"
        secret_file.write_text("secret_credentials_data")

        key_file = tmp_sessions / "key.aes"
        key_file.write_bytes(b"\x00" * 32)

        encrypted = engine.encrypt_session()
        assert encrypted is True

        assert not secret_file.exists()
        encrypted_secret = tmp_sessions / "credentials_test.txt.encrypted"
        assert encrypted_secret.exists()

        # Key material is deliberately NOT encrypted at rest (rotation loop
        # documented in cli/auto_crypto.py); it must survive untouched.
        assert key_file.exists()
        assert key_file.read_bytes()[:4] == b"\x00\x00\x00\x00"
        assert not (tmp_sessions / "key.aes.encrypted").exists()

        decrypted = engine.decrypt_session()
        assert decrypted is True

        assert secret_file.exists()
        assert secret_file.read_text() == "secret_credentials_data"

        assert key_file.exists()
        assert key_file.read_bytes()[:4] == b"\x00\x00\x00\x00"

    def test_operational_artifacts_stay_plaintext(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        cfg = AutoCryptoConfig(
            sessions_dir=str(tmp_sessions),
            auto_enabled=True,
            password_provider=lambda: "test-password-123",
        )
        engine = AutoCryptoEngine(cfg)
        payload = tmp_sessions / "payload.bin"
        payload.write_bytes(b"stage payload")
        stub = tmp_sessions / "stub.exe"
        stub.write_bytes(b"MZ stub")
        secret = tmp_sessions / "credentials_test.txt"
        secret.write_text("secret")

        assert engine.encrypt_session() is True
        assert payload.read_bytes() == b"stage payload"
        assert stub.read_bytes() == b"MZ stub"
        assert not secret.exists()
        assert (tmp_sessions / "credentials_test.txt.encrypted").exists()

    def test_salt_is_persisted(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        from cli.auto_crypto import SALT_FILE

        cfg = AutoCryptoConfig(
            sessions_dir=str(tmp_sessions),
            auto_enabled=True,
            password_provider=lambda: "password",
        )
        engine = AutoCryptoEngine(cfg)

        secret = tmp_sessions / "creds.txt"
        secret.write_text("data")

        engine.encrypt_session()

        salt_path = tmp_sessions / SALT_FILE
        assert salt_path.exists()
        assert salt_path.read_bytes()
        assert len(salt_path.read_bytes()) >= 16


class TestPasswordProvider:
    def test_build_provider_returns_callable(self):
        from cli.auto_crypto import build_password_provider_from_cli_login

        provider = build_password_provider_from_cli_login()
        assert callable(provider)


class TestHasPassword:
    def test_false_without_provider(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        engine = AutoCryptoEngine(AutoCryptoConfig(sessions_dir=str(tmp_sessions)))
        assert engine.has_password() is False

    def test_true_with_provider(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        engine = AutoCryptoEngine(AutoCryptoConfig(sessions_dir=str(tmp_sessions), password_provider=lambda: "secret"))
        assert engine.has_password() is True

    def test_false_when_provider_returns_empty(self, crypto_module, tmp_sessions):
        AutoCryptoConfig, AutoCryptoEngine = crypto_module
        engine = AutoCryptoEngine(AutoCryptoConfig(sessions_dir=str(tmp_sessions), password_provider=lambda: ""))
        assert engine.has_password() is False


class TestExitEncryptWiring:
    """qa/exit/EOF encrypt before leaving; atexit is only the backup net."""

    def _stub_shell(self, calls):
        from types import SimpleNamespace

        return SimpleNamespace(
            cmd=lambda line: None,
            _run_auto_encrypt=lambda: calls.append("encrypt"),
        )

    def test_qa_encrypts_before_exit(self, monkeypatch):
        import modules.lazy_loop as loop_module
        from cli.commands.session_ops import SessionOpsCommandSet

        monkeypatch.setattr(
            loop_module,
            "shutdown_loop_runtime",
            lambda reason="": {"cancelled_processes": 0, "paused_tasks": []},
        )
        monkeypatch.setattr(loop_module, "arm_exit_watchdog", lambda *a, **k: None)
        calls: list = []
        with pytest.raises(SystemExit):
            SessionOpsCommandSet.do_qa(self._stub_shell(calls), "")
        assert calls == ["encrypt"]

    def test_exit_encrypts_after_confirmation(self, monkeypatch):
        import builtins

        import modules.lazy_loop as loop_module
        from cli.commands.misc import MiscMigratedCommandSet

        monkeypatch.setattr(
            loop_module,
            "shutdown_loop_runtime",
            lambda reason="": {"cancelled_processes": 0, "paused_tasks": []},
        )
        monkeypatch.setattr(loop_module, "arm_exit_watchdog", lambda *a, **k: None)
        monkeypatch.setattr(builtins, "input", lambda *args, **kwargs: "s")
        calls: list = []
        with pytest.raises(SystemExit):
            MiscMigratedCommandSet.do_exit(self._stub_shell(calls), "")
        assert calls == ["encrypt"]

    def test_eof_encrypts_before_returning(self, monkeypatch):
        import modules.lazy_loop as loop_module
        from cli.commands.misc import MiscMigratedCommandSet

        monkeypatch.setattr(
            loop_module,
            "shutdown_loop_runtime",
            lambda reason="": {"cancelled_processes": 0, "paused_tasks": []},
        )
        calls: list = []
        assert MiscMigratedCommandSet.do_EOF(self._stub_shell(calls), "") is True
        assert calls == ["encrypt"]
