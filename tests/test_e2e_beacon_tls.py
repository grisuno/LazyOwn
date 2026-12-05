"""The beacon E2E harness honours the same c2_tls_verify modes as operators."""

from __future__ import annotations

import ssl
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from modules import e2e_beacon  # noqa: E402


def test_auto_mode_pins_the_repository_certificate():
    payload = {"c2_tls_verify": "auto"}
    assert e2e_beacon._c2_tls_verify(payload) == str(REPO_ROOT / "cert.pem")
    context = e2e_beacon._c2_ssl_context(payload)
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_true_mode_uses_the_system_store():
    context = e2e_beacon._c2_ssl_context({"c2_tls_verify": True})
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_false_mode_is_an_explicit_opt_out():
    context = e2e_beacon._c2_ssl_context({"c2_tls_verify": False})
    assert context.verify_mode == ssl.CERT_NONE
    assert context.check_hostname is False


def test_custom_bundle_path_is_honoured(tmp_path):
    bundle = tmp_path / "ca.pem"
    bundle.write_text((REPO_ROOT / "cert.pem").read_text(encoding="utf-8"), encoding="utf-8")
    assert e2e_beacon._c2_tls_verify({"c2_tls_verify": str(bundle)}) == str(bundle)
