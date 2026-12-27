"""Swarm fail-closed gates, cumulative risk budget, probe pacing, failover policy."""

from __future__ import annotations

import pytest

from modules import credential_probe, orchestrator_config
from modules.loop import paths, risk_budget, state_db, swarm, swarm_roles


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    return tmp_path


def test_swarm_graph_facts_drop_expired_and_retracted_facts(isolated_store):
    import modules.lazy_loop as loop

    task = loop.TaskStore().create("fact ttl")
    graph = loop.ExplorationGraph(task.task_id)
    graph.add_node("intent", "move laterally", state="pending", meta={"requires": ["foothold"], "target": "10.0.0.5"})
    assert swarm.eligible_intents(graph) == []
    recorded = swarm.record_scout_fact(graph, "foothold: shell", now=1000.0, ttl_sec=10.0)
    assert recorded["fact_id"] > 0
    assert [row["intent_id"] for row in recorded["eligible"]]
    assert swarm.eligible_intents(graph, now=1005.0)
    assert swarm.eligible_intents(graph, now=1011.0) == []
    assert swarm.graph_facts(graph, now=1011.0) == []

    swarm.record_scout_fact(graph, "foothold: shell", now=1000.0)
    assert swarm.eligible_intents(graph, now=1005.0)
    retracted = swarm.record_scout_fact(graph, "!foothold: shell", now=1006.0)
    assert retracted["retracted"] == 1
    assert swarm.eligible_intents(graph, now=1007.0) == []


def test_swarm_role_unknown_size_policy_and_high_risk_verifier_floor(monkeypatch):
    monkeypatch.setattr(swarm_roles, "CONFORMANCE_PATH", "/nonexistent/file.json")
    monkeypatch.setattr(swarm_roles, "_verb_matches", lambda intent, role: [])
    members = [
        {"name": "phi", "model": "llamacpp:phi-4", "priority": 9},
        {"name": "small", "model": "llamacpp:custom", "size_b": 4, "priority": 8},
        {"name": "main", "model": "llamacpp:custom", "size_b": 14, "priority": 5},
    ]
    assert swarm_roles.member_size_source(members[0]) == "unknown"
    assert swarm_roles.member_size_source(members[1]) == "declared"
    assert "phi" in {m["name"] for m in swarm_roles.order_for_role(members, "codegen", payload={})}

    enabled = {"orchestrator": {"swarm": {"enabled": True}}}
    assert {m["name"] for m in swarm_roles.order_for_role(members, "codegen", payload=enabled)} == {"main"}
    assert {m["name"] for m in swarm_roles.order_for_role(members, "verifier", payload=enabled)} == {"small", "main"}
    deny = {"orchestrator": {"swarm": {"enabled": True, "unknown_size_policy": "deny"}}}
    assert {m["name"] for m in swarm_roles.order_for_role(members, "codegen", payload=deny)} == {"main"}

    ordinary = swarm_roles.order_for_role(members, "verifier", payload=deny)
    high = swarm_roles.order_for_role(members, "verifier", payload=deny, high_risk=True)
    assert {m["name"] for m in ordinary} == {"small", "main"}
    assert {m["name"] for m in high} == {"main"}


def test_cumulative_campaign_risk_blocks_after_decay(isolated_store, monkeypatch):
    cfg = {
        "enabled": True,
        "mode": "enforce",
        "limit": 2.0,
        "campaign_limit": 2.3,
        "go_quiet": False,
        "cooldown_sec": 0.0,
        "decay_per_min": 0.25,
    }
    monkeypatch.setattr(risk_budget, "_config", lambda: cfg)
    for moment in (1000.0, 1100.0, 1200.0):
        risk_budget.charge("campaign-long", 1.0, phase="other", now=moment)
    state = risk_budget.current("campaign-long", now=1200.0)
    assert state["cumulative"] == pytest.approx(2.4)
    assert state["accumulated"] < state["limit"]
    assert state["cumulative_over_limit"] is True
    assert state["over_limit"] is True
    assert risk_budget.blocks_dispatch("campaign-long", now=1200.0) is True


def test_credential_probe_jitter_and_lockout_parking(isolated_store, monkeypatch):
    cfg = {
        "enabled": True,
        "window_sec": 900.0,
        "max_attempts_per_account": 3,
        "lockout_threshold": 0,
        "strict_host_key": True,
        "min_delay_sec": 1.0,
        "jitter_sec": 0.5,
    }
    monkeypatch.setattr(credential_probe, "_probe_config", lambda: cfg)
    sleeps: list[float] = []
    calls: list[str] = []
    monkeypatch.setitem(
        credential_probe._PROBES,
        "ssh",
        lambda t, u, s, p, timeout: calls.append("ssh") or (False, "ssh account locked"),
    )
    monkeypatch.setitem(
        credential_probe._PROBES,
        "smb",
        lambda t, u, s, p, timeout: calls.append("smb") or (False, "smb rejected"),
    )
    signals: list[str] = []
    monkeypatch.setattr(credential_probe, "_signal_spray_lockout", lambda target: signals.append(target))
    rows = credential_probe.validate_credentials(
        "10.0.0.9",
        [("alice", "Wrong1!"), ("alice", "Wrong2!")],
        [{"port": 22, "name": "ssh"}, {"port": 445, "name": "smb"}],
        now=1000.0,
        sleep_fn=sleeps.append,
        rng=lambda low, high: high,
    )
    assert calls == ["ssh"]
    assert signals == ["10.0.0.9"]
    assert len(rows) == 2 and all(not row.ok for row in rows)
    assert sleeps == []  # first failed probe locked the account, so no multi-probe sleep


def test_credential_probe_jitter_between_probes(isolated_store, monkeypatch):
    cfg = {
        "enabled": True,
        "window_sec": 900.0,
        "max_attempts_per_account": 4,
        "lockout_threshold": 0,
        "strict_host_key": True,
        "min_delay_sec": 1.0,
        "jitter_sec": 0.5,
    }
    monkeypatch.setattr(credential_probe, "_probe_config", lambda: cfg)
    monkeypatch.setitem(credential_probe._PROBES, "ssh", lambda t, u, s, p, timeout: (False, "rejected"))
    monkeypatch.setitem(credential_probe._PROBES, "smb", lambda t, u, s, p, timeout: (False, "rejected"))
    sleeps: list[float] = []
    credential_probe.validate_credentials(
        "10.0.0.9",
        [("alice", "Wrong1!")],
        [{"port": 22, "name": "ssh"}, {"port": 445, "name": "smb"}],
        now=1000.0,
        sleep_fn=sleeps.append,
        rng=lambda low, high: high,
    )
    assert sleeps == [1.5]


def test_failover_policy_never_leaks_prompt_to_cloud(monkeypatch):
    from modules import llm_failover_policy, llm_orchestrator

    members = [
        {"name": "local", "model": "llamacpp:local", "priority": 10},
        {"name": "cloud", "model": "groq:remote", "priority": 5},
    ]
    assert [m["name"] for m in llm_failover_policy.filter_chain(members, payload={"orchestrator": {"local_llm": {"failover": "cloud"}}})] == ["local", "cloud"]
    assert [m["name"] for m in llm_failover_policy.filter_chain(members, payload={"orchestrator": {"local_llm": {"failover": "deterministic"}}})] == ["local"]

    monkeypatch.setattr(orchestrator_config, "local_llm_config", lambda: {"failover": "deterministic", "local_only": False})
    seen: list[str] = []

    def walk(model, prompt, max_tokens):
        seen.append(model)
        raise RuntimeError("local down")

    result = llm_orchestrator.complete_with_fallback("secret target prompt", members=members, executor=walk, health=None, record=False)
    assert result.ok is False
    assert seen == ["llamacpp:local"]
    assert not any("groq" in spec for spec in seen)


def test_pause_reason_reports_fact_gate_and_risk_budget(isolated_store, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import pause_reason

    task = loop.TaskStore().create("pause reason")
    graph = loop.ExplorationGraph(task.task_id)
    graph.add_node("intent", "move laterally", state="pending", meta={"requires": ["foothold"]})
    reason = pause_reason.current_pause(task.task_id, store=loop.TaskStore())
    assert reason["paused"] is True
    assert reason["reason"] == "fact_gate"
    assert "foothold" in reason["detail"]

    monkeypatch.setattr(risk_budget, "blocks_dispatch", lambda *a, **k: True)
    monkeypatch.setattr(
        risk_budget,
        "current",
        lambda *a, **k: {"accumulated": 2.0, "limit": 2.0, "cumulative": 2.4, "campaign_limit": 2.4},
    )
    reason = pause_reason.current_pause(task.task_id, store=loop.TaskStore())
    assert reason["reason"] == "risk_budget"
    assert "cumulative=2.4/2.4" in reason["detail"]
