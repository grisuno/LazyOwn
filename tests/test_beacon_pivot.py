"""Tests for the operator-side beacon pivot planner and loop wiring."""

from __future__ import annotations

from pathlib import Path

from modules import beacon_loop
from modules.loop import beacon_pivot


def test_client_ip_extracts_dotted_address():
    assert beacon_pivot.client_ip("beacon_192_168_56_10_4c7fb69777e2") == "192.168.56.10"
    assert beacon_pivot.client_ip("no-ip-here") == ""


def test_parse_socks_ready_last_wins():
    records = [
        {"output": "SOCKS_READY 1080"},
        {"output": "noise"},
        {"output": "SOCKS_READY 1081"},
    ]
    assert beacon_pivot.parse_socks_ready(records) == 1081
    assert beacon_pivot.parse_socks_ready([]) is None


def test_parse_proxy_ready_pairs():
    records = [
        {"output": "Proxy started: 0.0.0.0:18080 -> 10.0.0.5:445"},
        {"output": "Proxy started: 0.0.0.0:18081 -> 10.0.0.5:5985"},
    ]
    assert beacon_pivot.parse_proxy_ready(records) == [
        ("0.0.0.0:18080", "10.0.0.5:445"),
        ("0.0.0.0:18081", "10.0.0.5:5985"),
    ]


def test_pivot_and_stop_commands_clamp_port():
    assert beacon_pivot.pivot_command(1080) == "socks:1080"
    assert beacon_pivot.stop_command(70000) == "stop_socks:65535"


def test_write_proxychains_and_filter(tmp_path):
    config = beacon_pivot.write_proxychains(tmp_path, "192.168.56.10", 1080)
    assert config is not None and config.is_file()
    body = config.read_text()
    assert "socks5 192.168.56.10 1080" in body
    filtered = beacon_pivot.proxychains_filter(config)("python3 x.py")
    assert filtered.startswith("proxychains4 -q -f ")
    assert filtered.endswith("python3 x.py")
    assert beacon_pivot.write_proxychains(tmp_path, "", 1080) is None


def test_run_lateral_missing_chain_returns_none(monkeypatch, tmp_path):
    import modules.chain_registry as registry

    monkeypatch.setattr(registry, "get", lambda _name: None)
    assert beacon_pivot.run_lateral("10.0.0.5", sessions_dir=tmp_path) is None


def _pivot_records(socks_ready: bool) -> list[dict]:
    records = [
        {"client": "linux", "command": "discover:", "output": "done", "discovered_ips": "192.168.56.20"},
        {"client": "linux", "command": "id", "output": "uid=0(root)"},
    ]
    if socks_ready:
        records.append({"client": "linux", "command": "socks:1080", "output": "SOCKS_READY 1080"})
    return records


def _run(monkeypatch, records, runner):
    monkeypatch.setattr(beacon_loop, "read_records", lambda *_a, **_k: list(records))
    monkeypatch.setattr(beacon_loop, "queue_beacon_command", lambda *_a, **_k: True)
    monkeypatch.setattr(beacon_loop, "_record_new_peers", lambda *_a, **_k: 0)
    monkeypatch.setattr(beacon_loop, "_scope_predicate", lambda: (lambda _ip: True))
    config = beacon_loop.BeaconLoopConfig(
        client_id="beacon_192_168_56_10_4c7fb69777e2",
        goal="lateral movement",
        rounds=1,
        round_interval_s=0,
        llm_enabled=False,
        platform="linux",
    )
    return beacon_loop.run_beacon_loop(
        config,
        log=lambda _line: None,
        sleep=lambda _s: None,
        sessions_dir=Path("sessions"),
        lateral_runner=runner,
    )


def test_beacon_loop_pivot_queues_socks(monkeypatch):
    report = _run(monkeypatch, _pivot_records(socks_ready=False), lambda peers, opts: None)
    assert "socks:1080" in report.commands_queued


def test_beacon_loop_pivot_runs_lateral_when_ready(monkeypatch):
    calls: list[tuple[list[str], dict]] = []

    def runner(peers, options):
        calls.append((peers, options))

    report = _run(monkeypatch, _pivot_records(socks_ready=True), runner)
    assert calls, "lateral_runner must be called once SOCKS_READY is seen"
    peers, options = calls[0]
    assert "192.168.56.20" in peers
    assert options["pivot_host"] == "192.168.56.10"
    assert options["pivot_port"] == 1080
    assert any("lateral chain started" in note for note in report.notes)
