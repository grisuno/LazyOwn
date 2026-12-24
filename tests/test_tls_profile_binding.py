"""Go implant binds uTLS hello to the configured TLS profile, never random."""

from __future__ import annotations

from pathlib import Path

from modules.c2_builder import _tls_profile_library

ROOT = Path(__file__).resolve().parent.parent


def test_tls_profile_library_reads_payload_override():
    assert _tls_profile_library({}) == "chrome_120"
    assert _tls_profile_library({"c2_tls": {"ja3_fingerprint_library": "firefox_120"}}) == "firefox_120"
    assert _tls_profile_library({"ja3_fingerprint_library": "edge_120"}) == "edge_120"


def test_go_source_uses_configured_hello_profile():
    source = (ROOT / "sessions/implant/implant_crypt.go").read_text(encoding="utf-8")
    assert 'TLSProfile = "{tls_profile}"' in source
    assert "switch strings.ToLower(strings.TrimSpace(TLSProfile))" in source
    assert "utls.HelloFirefox_Auto" in source
    assert "mathrand.Intn(len(choices))" not in source
    builder = (ROOT / "modules/c2_builder.py").read_text(encoding="utf-8")
    assert '"tls_profile": _tls_profile_library(self.params)' in builder
