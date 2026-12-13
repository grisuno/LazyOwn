"""Tests for lazygui/config/c2_endpoint.py - live C2 endpoint discovery.

Covers:
    - payload.json parsing and configured host/port/scheme precedence
    - saved URL retention (loopback, matching host) and stale-host fallback
    - live credentials-file precedence over persisted settings
"""

from __future__ import annotations

import json

from lazygui.config.c2_endpoint import (
    DEFAULT_C2_PORT,
    configured_host,
    configured_port,
    configured_scheme,
    load_payload,
    payload_base_url,
    resolve_base_url,
    resolve_credentials,
)


def _write_payload(root, data):
    (root / "payload.json").write_text(json.dumps(data), encoding="utf-8")


def _write_credentials(root, username, password):
    (root / ".c2_credentials.txt").write_text(
        f"USERNAME={username}\nPASSWORD={password}\n",
        encoding="utf-8",
    )


class TestPayloadFacts:
    def test_load_payload_missing_returns_empty(self, tmp_path):
        assert load_payload(tmp_path) == {}

    def test_load_payload_invalid_returns_empty(self, tmp_path):
        (tmp_path / "payload.json").write_text("{not json", encoding="utf-8")
        assert load_payload(tmp_path) == {}

    def test_configured_host_prefers_bind_address(self):
        assert configured_host({"c2_bind_address": "192.168.56.1", "lhost": "10.0.0.5"}) == "192.168.56.1"

    def test_configured_host_falls_back_to_lhost(self):
        assert configured_host({"lhost": "10.0.0.5"}) == "10.0.0.5"

    def test_configured_host_defaults_to_loopback(self):
        assert configured_host({}) == "127.0.0.1"

    def test_configured_port_coerces_and_defaults(self):
        assert configured_port({"c2_port": "8443"}) == 8443
        assert configured_port({"c2_port": "nope"}) == DEFAULT_C2_PORT
        assert configured_port({}) == DEFAULT_C2_PORT

    def test_configured_scheme_https_only_with_tls_pair(self, tmp_path):
        assert configured_scheme(tmp_path) == "http"
        (tmp_path / "cert.pem").write_text("cert", encoding="utf-8")
        assert configured_scheme(tmp_path) == "http"
        (tmp_path / "key.pem").write_text("key", encoding="utf-8")
        assert configured_scheme(tmp_path) == "https"

    def test_payload_base_url(self, tmp_path):
        _write_payload(tmp_path, {"c2_bind_address": "192.168.56.1", "c2_port": 4444})
        assert payload_base_url(tmp_path) == "http://192.168.56.1:4444"


class TestResolveBaseUrl:
    def test_empty_saved_returns_derived(self, tmp_path):
        _write_payload(tmp_path, {"c2_bind_address": "192.168.56.1", "c2_port": 4444})
        assert resolve_base_url(tmp_path, "") == "http://192.168.56.1:4444"

    def test_loopback_saved_is_kept(self, tmp_path):
        _write_payload(tmp_path, {"c2_bind_address": "192.168.56.1", "c2_port": 4444})
        assert resolve_base_url(tmp_path, "https://127.0.0.1:9000") == "https://127.0.0.1:9000"

    def test_matching_host_saved_is_kept(self, tmp_path):
        _write_payload(tmp_path, {"c2_bind_address": "192.168.56.1", "c2_port": 4444})
        assert resolve_base_url(tmp_path, "https://192.168.56.1:8443") == "https://192.168.56.1:8443"

    def test_unreachable_saved_falls_back_to_payload(self, tmp_path):
        _write_payload(tmp_path, {"c2_bind_address": "192.168.56.1", "c2_port": 4444})
        stale = "https://192.0.2.1:4444"
        assert resolve_base_url(tmp_path, stale) == "http://192.168.56.1:4444"


class TestResolveCredentials:
    def test_live_file_wins_over_saved(self, tmp_path):
        _write_credentials(tmp_path, "fresh", "fresh-pass")
        assert resolve_credentials(tmp_path, "stale", "stale-pass") == (
            "fresh",
            "fresh-pass",
            "credentials file",
        )

    def test_saved_used_without_file(self, tmp_path):
        assert resolve_credentials(tmp_path, "operator", "secret") == (
            "operator",
            "secret",
            "saved settings",
        )

    def test_empty_when_nothing_available(self, tmp_path):
        assert resolve_credentials(tmp_path, "", "") == ("", "", "none")
