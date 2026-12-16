"""Discovery-coverage gate contracts."""

from __future__ import annotations

import pytest

from modules.loop import discovery_gate
from modules.loop.discovery_gate import DiscoveryArtifact


def _graph(tmp_path, monkeypatch, task: str = "t0001"):
    import modules.lazy_loop as loop
    from modules.loop import paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    from modules.lazy_engine import LazyEngine

    engine = LazyEngine()
    task_id = engine.create_task("discovery gate")["task_id"]
    return loop.ExplorationGraph(task_id)


def _complete() -> DiscoveryArtifact:
    return DiscoveryArtifact.from_mapping(
        {
            "wordlist": "skills/api-recon/wordlists/api.txt",
            "entries_tested": 120,
            "nested_paths": ["/api/v1/users/1"],
            "parameters_tested": ["id", "role"],
            "method_matrix": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            "static_docs_js_reviewed": ["/docs/swagger.json", "/static/app.js"],
        }
    )


def test_missing_checks_require_all_five():
    missing = DiscoveryArtifact().missing_checks()
    assert len(missing) == 5
    assert _complete().missing_checks() == []
    short = DiscoveryArtifact.from_mapping({"wordlist": "api.txt", "entries_tested": 49})
    assert any("entries_tested" in item for item in short.missing_checks())


def test_exhaustion_claim_detection_is_narrow():
    assert discovery_gate.is_exhaustion_claim("route space exhausted on app.test")
    assert discovery_gate.is_exhaustion_claim("no more endpoints after the wordlist run")
    assert discovery_gate.is_exhaustion_claim("all 12 root nouns returned 404")
    assert not discovery_gate.is_exhaustion_claim("token budget exhausted")
    assert not discovery_gate.is_exhaustion_claim("enumerate nested paths under /api")


def test_extract_hosts_reads_urls_ips_and_bare_hosts_without_filenames():
    hosts = discovery_gate.extract_hosts(
        "Probe https://App.Test:8443/api and 10.0.0.5, then review app.test/static/app.js and notes.txt"
    )
    assert "app.test" in hosts
    assert "10.0.0.5" in hosts
    assert "notes.txt" not in hosts
    assert "app.js" not in hosts


def test_complete_artifact_unlocks_the_claim(tmp_path, monkeypatch):
    graph = _graph(tmp_path, monkeypatch)
    blocked, reason = discovery_gate.check(graph, "app.test route space exhausted")
    assert blocked is False
    assert "app.test" in reason
    discovery_gate.record(graph, "app.test", _complete())
    allowed, reason = discovery_gate.check(graph, "app.test route space exhausted")
    assert allowed is True
    assert reason == ""


def test_incomplete_artifact_lists_the_missing_check(tmp_path, monkeypatch):
    graph = _graph(tmp_path, monkeypatch)
    discovery_gate.record(graph, "app.test", DiscoveryArtifact.from_mapping({"wordlist": "api.txt"}))
    allowed, reason = discovery_gate.check(graph, "https://app.test route space exhausted")
    assert allowed is False
    assert "parameters tested" in reason
    assert "record_discovery_coverage" in reason


def test_claim_without_host_is_refused(tmp_path, monkeypatch):
    graph = _graph(tmp_path, monkeypatch)
    allowed, reason = discovery_gate.check(graph, "route space exhausted")
    assert allowed is False
    assert "must name the host" in reason


def test_non_claim_is_always_allowed(tmp_path, monkeypatch):
    graph = _graph(tmp_path, monkeypatch)
    assert discovery_gate.check(graph, "probe /api/login for SQL injection") == (True, "")


def test_record_rejects_empty_host(tmp_path, monkeypatch):
    graph = _graph(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        discovery_gate.record(graph, "  ", _complete())


def test_enabled_reads_loop_intel_config(monkeypatch):
    import modules.orchestrator_config as oc

    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": False})
    assert discovery_gate.enabled() is False
    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": True})
    assert discovery_gate.enabled() is True


def test_host_normalization_strips_scheme_path_and_port():
    assert discovery_gate._clean_host("https://API.Test/v1/users?id=1") == "api.test"
    assert discovery_gate._clean_host("api.test:8443/admin") == "api.test"
    assert discovery_gate._clean_host("api.test/v1") == "api.test"
    assert discovery_gate._clean_host("[2001:db8::1]:443") == "2001:db8::1"
    assert discovery_gate._clean_host("API.TEST.") == "api.test"


def test_record_derives_the_host_from_a_url_surface(tmp_path, monkeypatch):
    graph = _graph(tmp_path, monkeypatch)
    node = discovery_gate.record(graph, "", _complete(), surface="https://api.test/v1/users")
    assert node.meta["host"] == "api.test"
