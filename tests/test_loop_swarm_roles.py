"""Swarm roles: per-role floors, conformance affinity and verb BM25 bidding."""

from __future__ import annotations

from modules.loop import swarm_roles


def _members() -> list[dict]:
    return [
        {"name": "small", "model": "llamacpp:qwen-4b", "priority": 9},
        {"name": "main", "model": "llamacpp:qwen-14b", "priority": 5},
        {"name": "cloud", "model": "groq:gpt-oss-120b", "priority": 1},
    ]


def test_role_profiles_and_floors(monkeypatch):
    assert swarm_roles.role_for_agent("worker") == "codegen"
    assert swarm_roles.role_for_agent("retester") == "verifier"
    assert swarm_roles.role_for_agent("mutator") == "mutator"
    assert swarm_roles.min_model_b_for("codegen", {}) == 7.0
    assert swarm_roles.min_model_b_for("verifier", {}) == 3.0
    assert swarm_roles.min_model_b_for("scout", {}) == 0.0
    override = {"orchestrator": {"swarm": {"roles": {"verifier": {"min_model_b": 1.0}}}}}
    assert swarm_roles.min_model_b_for("verifier", override) == 1.0
    assert swarm_roles.min_model_b_for("verifier", {"loop_swarm_role_min_model_b": {"verifier": 2.5}}) == 2.5
    assert swarm_roles.order_for_role(_members(), "scout", payload={}) == []
    assert "scout" not in swarm_roles.llm_role_roles()


def test_role_floor_filters_and_verifier_accepts_small_model(monkeypatch):
    monkeypatch.setattr(swarm_roles, "CONFORMANCE_PATH", "/nonexistent/file.json")
    monkeypatch.setattr(swarm_roles, "_verb_matches", lambda intent, role: [])
    codegen = swarm_roles.order_for_role(_members(), "codegen", payload={})
    names = [m["name"] for m in codegen]
    assert "small" not in names
    assert set(names) == {"main", "cloud"}
    verifier = swarm_roles.order_for_role(_members(), "verifier", payload={})
    assert {m["name"] for m in verifier} == {"small", "main", "cloud"}
    mutator = swarm_roles.order_for_role(_members(), "mutator", payload={})
    assert "small" in {m["name"] for m in mutator}


def test_conformance_affinity_wins_order(tmp_path, monkeypatch):
    conf = tmp_path / "llm_conformance.json"
    conf.write_text('{"affinity": {"mirror": "small", "coder": "main"}}', encoding="utf-8")
    monkeypatch.setattr(swarm_roles, "CONFORMANCE_PATH", conf)
    monkeypatch.setattr(swarm_roles, "_verb_matches", lambda intent, role: [])
    verifier = swarm_roles.order_for_role(_members(), "verifier", payload={})
    assert verifier[0]["name"] == "small"
    codegen = swarm_roles.order_for_role(_members(), "codegen", payload={})
    assert codegen[0]["name"] == "main"


def test_verb_index_bm25_bids_member_with_matching_skill(monkeypatch):
    monkeypatch.setattr(swarm_roles, "CONFORMANCE_PATH", "/nonexistent/file.json")
    monkeypatch.setattr(swarm_roles, "_verb_matches", lambda intent, role: ["lazynmap", "enum4linux"])
    members = [
        {"name": "web", "model": "llamacpp:14b", "skills": ["gobuster", "ffuf"], "priority": 9},
        {"name": "smb", "model": "llamacpp:14b", "skills": ["lazynmap", "enum4linux"], "priority": 1},
    ]
    ordered = swarm_roles.order_for_role(members, "codegen", intent_text="enumerate smb", payload={})
    assert ordered[0]["name"] == "smb"
    assert swarm_roles.affinity_score(members[1], "codegen", intent_text="enumerate smb") > 0


def test_member_size_parsing_and_prompt_role():
    assert swarm_roles.member_size_b({"model": "llamacpp:Qwen3.8-27B"}) == 27.0
    assert swarm_roles.member_size_b({"name": "groq-cloud", "model": "groq:120b"}) == 120.0
    assert swarm_roles.member_size_b({"name": "unknown", "model": "groq:gpt-oss"}) is None
    assert swarm_roles.prompt_role("verifier") == "mirror"
    assert swarm_roles.prompt_role("planner") == "sage"
