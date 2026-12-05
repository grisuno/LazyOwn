"""A missing OS keyring backend must not flood the C2 log on every read."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from core import crypto


class _BrokenKeyring(SimpleNamespace):
    def get_password(self, service: str, account: str) -> str:
        raise RuntimeError("No recommended backend was available")

    def set_password(self, service: str, account: str, value: str) -> None:
        raise RuntimeError("No recommended backend was available")


def test_keyring_backend_failure_is_cached_without_warning(monkeypatch, caplog):
    monkeypatch.setattr(crypto, "_KEYRING_DISABLED", False)
    monkeypatch.setitem(sys.modules, "keyring", _BrokenKeyring())
    caplog.set_level("WARNING", logger="core.crypto")

    assert crypto._keyring_secret() is None
    assert crypto._keyring_secret() is None

    assert crypto._KEYRING_DISABLED is True
    assert not [record for record in caplog.records if record.levelname == "WARNING"]
