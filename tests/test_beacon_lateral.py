"""Tests for the beacon lateral-movement planner and loop integration."""

from __future__ import annotations

from modules import beacon_loop
from modules.loop import beacon_lateral


def _allow_scope(monkeypatch):
    monkeypatch.setattr(beacon_loop, "_scope_predicate", lambda: lambda _ip: True)


def test_parse_discovered_ips_structured_and_text():
    records = [
        {"discovered_ips": "10.0.0.5, 10.0.0.6"},
        {"output": "scan done DISCOVERED_IPS 10.0.0.7,10.0.0.5"},
        {"output": "no ips here"},
    ]
    assert beacon_lateral.parse_discovered_ips(records) == ["10.0.0.5", "10.0.0.6", "10.0.0.7"]


def test_parse_lateral_outcomes_last_wins():
    records = [
        {"output": "LATERAL_FAIL 10.0.0.5 no-key"},
        {"output": "LATERAL_OK 10.0.0.6 ssh"},
        {"output": "LATERAL_OK 10.0.0.5 ssh"},
    ]
    outcomes = beacon_lateral.parse_lateral_outcomes(records)
    assert outcomes["10.0.0.5"] == {"ok": "1", "mechanism": "ssh"}
    assert outcomes["10.0.0.6"]["ok"] == "1"


def test_is_private_peer_rejects_public_and_edges():
    assert beacon_lateral.is_private_peer("10.0.0.5") is True
    assert beacon_lateral.is_private_peer("192.168.56.20") is True
    assert beacon_lateral.is_private_peer("8.8.8.8") is False
    assert beacon_lateral.is_private_peer("10.0.0.0") is False
    assert beacon_lateral.is_private_peer("10.0.0.255") is False
    assert beacon_lateral.is_private_peer("127.0.0.1") is False


def test_select_peers_excludes_self_and_operator():
    peers = beacon_lateral.select_peers(
        ["10.0.0.5", "10.0.0.6", "10.0.0.7"],
        self_hosts={"10.0.0.7"},
        authorized=lambda _ip: True,
    )
    assert peers == ["10.0.0.5", "10.0.0.6"]


def test_next_lateral_commands_credential_first():
    commands = beacon_lateral.next_lateral_commands(["10.0.0.5"], outcomes={}, records=[])
    assert [c.command for c in commands] == ["lateral:10.0.0.5"]
    assert commands[0].mechanism == "cred"


def test_next_lateral_commands_socks_after_failure():
    records = [{"command": "lateral:10.0.0.5"}]
    outcomes = {"10.0.0.5": {"ok": "0", "mechanism": ""}}
    commands = beacon_lateral.next_lateral_commands(["10.0.0.5"], outcomes, records)
    assert [c.command for c in commands] == ["socks:1080"]


def test_next_lateral_commands_proxy_after_socks():
    records = [{"command": "lateral:10.0.0.5"}, {"command": "socks:1080"}]
    outcomes = {"10.0.0.5": {"ok": "0", "mechanism": ""}}
    commands = beacon_lateral.next_lateral_commands(["10.0.0.5"], outcomes, records)
    assert commands
    assert all(c.command.startswith("proxy:") for c in commands)
    assert commands[0].command.startswith("proxy:0.0.0.0:18080:10.0.0.5:")


def test_next_lateral_commands_success_stops():
    outcomes = {"10.0.0.5": {"ok": "1", "mechanism": "ssh"}}
    assert beacon_lateral.next_lateral_commands(["10.0.0.5"], outcomes, []) == []


def test_heuristic_plan_adds_lateral_after_discovery(monkeypatch):
    _allow_scope(monkeypatch)
    records = [
        {"command": "portscan:", "output": "done"},
        {"command": "discover:", "discovered_ips": "10.0.0.5"},
    ]
    plan = beacon_loop.heuristic_plan("lateral movement", "linux", records, client_id="")
    assert "lateral:10.0.0.5" in plan


def test_heuristic_plan_skips_public_peers(monkeypatch):
    _allow_scope(monkeypatch)
    records = [{"command": "discover:", "discovered_ips": "8.8.8.8"}]
    plan = beacon_loop.heuristic_plan("lateral movement", "linux", records, client_id="")
    assert not any(command.startswith("lateral:") for command in plan)


def test_heuristic_plan_socks_fallback(monkeypatch):
    _allow_scope(monkeypatch)
    records = [
        {"command": "discover:", "discovered_ips": "10.0.0.5"},
        {"command": "lateral:10.0.0.5", "output": "LATERAL_FAIL 10.0.0.5 no-key"},
    ]
    plan = beacon_loop.heuristic_plan("lateral movement", "linux", records, client_id="")
    assert "socks:1080" in plan


def test_lateral_capability_commands_are_allowed():
    assert beacon_loop._validate_candidate("lateral:10.0.0.5") == "lateral:10.0.0.5"
    assert beacon_loop._validate_candidate("socks:1080") == "socks:1080"
    assert beacon_loop._validate_candidate("proxy:0.0.0.0:18080:10.0.0.5:445") is not None


def test_scope_predicate_fails_closed_on_payload_error(monkeypatch):
    import core.config as config

    def _broken():
        raise RuntimeError("payload unreadable")

    monkeypatch.setattr(config, "load_payload", _broken)
    predicate = beacon_loop._scope_predicate()
    assert predicate("10.0.0.5") is False


def test_scope_predicate_denies_when_scope_missing_under_enforcement(monkeypatch):
    import core.config as config

    monkeypatch.setattr(config, "load_payload", lambda: {"scope_enforcement": "enforce", "scope": []})
    predicate = beacon_loop._scope_predicate()
    assert predicate("10.0.0.5") is False
    monkeypatch.setattr(config, "load_payload", lambda: {"scope_enforcement": "off"})
    assert beacon_loop._scope_predicate()("10.0.0.5") is True
