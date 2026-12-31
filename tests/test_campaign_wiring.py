"""Regression tests: world-model noise, read-only guard, report gate, apt wiring."""

from __future__ import annotations

import json

import pytest

from core.host_policy import is_ingestible_ip, is_world_host
from modules import apt_feedback, apt_persona, lazy_loop
from modules.loop import runtime_risk, state_db


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    import modules.loop.paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    return tmp_path


@pytest.fixture()
def isolated_loop_db(tmp_path, monkeypatch):
    db = tmp_path / "loop.db"
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(db))
    state_db.reset_schema_cache()
    yield tmp_path
    state_db.reset_schema_cache()


def test_numeric_dotted_noise_is_not_a_world_host():
    assert is_world_host("10.0.0.5") is True
    assert is_world_host("example.com") is True
    assert is_world_host("1.2.5.485") is False
    assert is_world_host("9.00.00.1") is False
    assert is_world_host("beacon_10_0_0_5_abc") is False
    assert is_world_host("sandbox") is False


def test_ingestible_ip_rejects_version_and_reserved_noise():
    for bad in ("0.7.9.4", "1.2.5.485", "224.0.0.251", "0.0.0.0", "version"):
        assert is_ingestible_ip(bad) is False, bad
    for good in ("10.0.0.5", "192.168.122.127", "127.0.0.1", "8.8.8.8"):
        assert is_ingestible_ip(good) is True, good


def test_graph_extraction_ignores_versions_and_non_observation_nodes():
    from modules import lazy_bridge

    graph = {
        "nodes": [
            {"kind": "fact", "text": "banner version 0.7.9.4 on 10.0.0.5 and bad 1.2.5.485"},
            {"kind": "intent", "text": "scan 10.9.9.9"},
            {"kind": "goal", "text": "pwn 10.8.8.8"},
        ]
    }
    observed = lazy_bridge._extract_hosts_from_graph(graph)
    assert set(observed) == {"10.0.0.5"}


def test_world_model_rejects_invalid_host_keys(tmp_path):
    from modules.world_model import WorldModel

    wm = WorldModel(path=str(tmp_path / "wm.json"))
    wm.add_host("beacon_10_0_0_5_abc")
    wm.add_host("1.2.5.485")
    wm.add_host("10.0.0.5")
    hosts = wm.snapshot().get("hosts", {})
    assert set(hosts) == {"10.0.0.5"}
    wm.reset()


def test_asset_graph_rejects_invalid_ip_and_cidr(isolated_store):
    graph = lazy_loop.AssetGraph()
    with pytest.raises(ValueError, match="invalid host"):
        graph.insert("ip", "1.2.5.485")
    with pytest.raises(ValueError, match="invalid host"):
        graph.insert("ip", "0.7.9.4")
    with pytest.raises(ValueError, match="invalid CIDR"):
        graph.insert("cidr", "10.0.0.0/33")
    assert graph.insert("ip", "10.0.0.5").value == "10.0.0.5"


def test_scope_extraction_skips_version_and_malformed_ips():
    items = lazy_loop.extract_scope_items("compromise 10.0.0.5 not 0.7.9.4 nor 1.2.5.485")
    ips = [item["value"] for item in items if item["kind"] == "ip"]
    assert ips == ["10.0.0.5"]


def test_curl_to_dev_null_is_read_only_and_auto_approvable():
    from modules.loop.worker_execution import _probe_flags_denied

    cmd = "curl -s -o /dev/null -w '%{http_code} %{redirect_url}' http://192.168.122.127:80"
    assert runtime_risk.command_surface(cmd) == "read_only"
    assert (
        _probe_flags_denied("curl", ["-s", "-o", "/dev/null", "-w", "%{http_code}", "http://192.168.122.127:80"])
        is False
    )
    assert _probe_flags_denied("curl", ["-s", "-o", "/tmp/out", "http://192.168.122.127:80"]) is True
    assert runtime_risk.command_surface("curl -s -o /tmp/out http://192.168.122.127:80") == "mutate"


def test_curl_probe_does_not_trigger_first_contact_write(isolated_loop_db):
    cmd = "curl -s -o /dev/null -w '%{http_code} %{redirect_url}' http://192.168.122.127:80"
    verdict = runtime_risk.assess_call("Bash", cmd, task_id="t-curl", mode_override="enforce")
    assert "first_contact_write" not in {signal["id"] for signal in verdict["signals"]}
    assert verdict["action"] == "allow"
    write = runtime_risk.assess_call(
        "Bash", "curl -X POST http://192.168.122.127/login", task_id="t-curl-2", mode_override="enforce"
    )
    assert "first_contact_write" in {signal["id"] for signal in write["signals"]}


def test_scan_artifacts_gate(tmp_path):
    from modules.nmap_fingerprint import scan_artifacts_present

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    assert scan_artifacts_present("10.0.0.5", sessions_dir=str(sessions)) is False
    (sessions / "scan_10.0.0.5.nmap.xml").write_text("")
    assert scan_artifacts_present("10.0.0.5", sessions_dir=str(sessions)) is False
    (sessions / "scan_10.0.0.5.nmap.xml").write_text("<nmaprun/>")
    assert scan_artifacts_present("10.0.0.5", sessions_dir=str(sessions)) is True


def test_parse_loop_line_persona_and_campaign_flags():
    from modules.lazy_runner import parse_loop_line

    single = parse_loop_line("--target 10.0.0.5 --persona APT28 gain access")
    assert single.persona == "APT28"
    assert single.personas == ()
    assert single.campaign is False
    multi = parse_loop_line("--target 10.0.0.5 --personas APT28,FIN7 sweep")
    assert multi.personas == ("apt28", "fin7")
    all_personas = parse_loop_line("--target 10.0.0.5 --campaign sweep")
    assert all_personas.campaign is True


def test_ensure_task_persona_binds_deterministically(isolated_store):
    from modules.loop.stores import TaskStore

    store = TaskStore()
    task = store.create("gain access", "persona wiring test")
    first = apt_persona.ensure_task_persona(task.task_id, explicit="APT28")
    second = apt_persona.ensure_task_persona(task.task_id)
    assert first == "APT28"
    assert second == "APT28"
    record = TaskStore().get(task.task_id) or {}
    assert record.get("apt_persona") == "APT28"
    assert record.get("apt_persona_enabled") is True
    assert record.get("playbook")


def test_finalize_task_writes_feedback_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr(apt_feedback, "_feedback_dir", lambda: tmp_path)
    result = {
        "task_id": "t-feedback",
        "status": "done",
        "verdict": {"verdict": "achieved", "coverage_pct": 50},
        "overview": {"facts": 4, "findings": 1},
        "rounds": 2,
    }
    summary = apt_feedback.finalize_task("t-feedback", result, persona="APT29", target="10.0.0.5", poll=False)
    assert summary["row"]["persona"] == "APT29"
    assert summary["row"]["outcome"] == "foothold"
    assert summary["artifact"]
    payload = json.loads((tmp_path / "t-feedback_feedback.json").read_text())
    assert payload["persona"] == "APT29"
    assert "epoch_curve" in payload and "mutation_candidates" in payload


def test_finalize_campaign_emits_event_and_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(apt_feedback, "_feedback_dir", lambda: tmp_path)
    captured = {}

    def fake_emit(manifest, rows, sinks=None):
        captured["manifest"] = manifest
        captured["rows"] = rows
        return {"event_bus": True}

    monkeypatch.setattr(apt_feedback, "emit_campaign_complete", fake_emit)
    manifest = {"campaign_id": "camp_x", "goal": "g", "target": "10.0.0.5", "entries": []}
    entries = [{"persona": "APT28", "task_id": "t1"}, {"persona": "FIN7", "task_id": "t2"}]
    results = {"APT28": {"task_id": "t1", "status": "done"}, "FIN7": {"task_id": "t2", "status": "failed"}}
    summary = apt_feedback.finalize_campaign(manifest, entries, results, poll=False)
    assert len(summary["rows"]) == 2
    assert captured["manifest"]["campaign_id"] == "camp_x"
    assert len(captured["rows"]) == 2
    assert summary["artifact"]
    assert (tmp_path / "camp_x_feedback.json").is_file()


def test_poll_loop_alerts_fast_without_configured_vendors(monkeypatch):
    monkeypatch.setattr(apt_feedback, "configured_vendors", lambda: [])
    summary = apt_feedback.poll_loop_alerts("t-none", persona="APT28")
    assert summary["total"] == 0
    assert summary["errors"] == []
