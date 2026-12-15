"""Noise governor pacing, backoff and GET cache contract."""

from __future__ import annotations

import time

from modules.loop.noise_governor import NoiseGovernor


def test_in_flight_cap_blocks_second_request_until_release():
    governor = NoiseGovernor(rps=1000, burst=4, max_in_flight=1)
    assert governor.wait("10.0.0.5", max_wait=0.2) is True
    assert governor.wait("10.0.0.5", max_wait=0.05) is False
    governor.release("10.0.0.5", 200)
    assert governor.wait("10.0.0.5", max_wait=0.2) is True
    governor.release("10.0.0.5", 200)


def test_429_opens_a_backoff_window():
    governor = NoiseGovernor(rps=1000, burst=4, max_in_flight=1)
    assert governor.wait("host", max_wait=0.2) is True
    governor.release("host", 429)
    assert governor.wait("host", max_wait=0.05) is False


def test_get_cache_is_short_lived_and_get_only():
    governor = NoiseGovernor(cache_ttl_sec=1.0)
    governor.store("GET", "http://host/a", 200, "OK", [("X", "1")], b"body")
    assert governor.cached("GET", "http://host/a")["body"] == b"body"
    assert governor.cached("POST", "http://host/a") is None
    governor.store("GET", "http://host/b", 200, "OK", [], b"x" * (300 * 1024))
    assert governor.cached("GET", "http://host/b") is None


def test_cache_expires():
    governor = NoiseGovernor(cache_ttl_sec=0.1)
    governor.store("GET", "http://host/a", 200, "OK", [], b"body")
    time.sleep(0.12)
    assert governor.cached("GET", "http://host/a") is None


def test_credential_bearing_requests_bypass_the_cache():
    governor = NoiseGovernor(cache_ttl_sec=30.0)
    governor.store("GET", "http://host/a", 200, "OK", [], b"private", {"Cookie": "sid=1"})
    assert governor.cached("GET", "http://host/a", {"Cookie": "sid=1"}) is None
    governor.store("GET", "http://host/b", 200, "OK", [], b"public", {"User-Agent": "x"})
    assert governor.cached("GET", "http://host/b", {"User-Agent": "x"})["body"] == b"public"


def test_prompt_block_renders_low_and_slow_flags(monkeypatch):
    import modules.orchestrator_config as oc
    from modules.loop.noise_governor import prompt_block

    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": True, "rps": 1.0, "max_in_flight": 1})
    block = prompt_block()
    assert "-T2" in block
    assert "threads 1" in block
    assert "1000ms" in block
    assert "not a target fact" in block


def test_prompt_block_empty_when_disabled_or_unpaced(monkeypatch):
    import modules.orchestrator_config as oc
    from modules.loop.noise_governor import prompt_block

    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": False, "rps": 2.0})
    assert prompt_block() == ""
    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": True, "rps": 0})
    assert prompt_block() == ""
