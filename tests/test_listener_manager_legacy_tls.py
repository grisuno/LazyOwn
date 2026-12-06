"""Legacy TLS listener context is opt-in and never the default."""

from __future__ import annotations

import ssl
from pathlib import Path

from modules import listener_manager

REPO = Path(__file__).resolve().parent.parent


def test_legacy_tls_off_by_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cert.pem").write_text("x")
    (tmp_path / "key.pem").write_text("x")
    assert listener_manager._legacy_ssl_context({"c2_legacy_tls": "False"}) is None


def test_legacy_tls_context_accepts_tls1_when_enabled(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    context = listener_manager._legacy_ssl_context({"c2_legacy_tls": "True"})
    if not (REPO / "cert.pem").is_file():
        assert context is None
        return
    assert isinstance(context, ssl.SSLContext)
    assert context.minimum_version == ssl.TLSVersion.TLSv1
    assert context.maximum_version == ssl.TLSVersion.TLSv1_2
