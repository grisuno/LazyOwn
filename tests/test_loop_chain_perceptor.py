"""Deterministic unlocked-chain perceptor contract."""

from __future__ import annotations

from types import SimpleNamespace

from modules.loop import chain_perceptor, planner_core
from modules.loop.candidate_provider import default_providers


class _Graph:
    def __init__(self, facts=None, findings=None, intents=None):
        self._nodes = {
            "fact": list(facts or []),
            "finding": list(findings or []),
            "intent": list(intents or []),
        }

    def list(self, kind):
        return list(self._nodes.get(kind, []))


def _node(node_id, kind, text, meta=None, state="done"):
    return SimpleNamespace(node_id=node_id, kind=kind, text=text, meta=dict(meta or {}), state=state)


def test_lfi_and_sqli_findings_unlock_chained_followups():
    graph = _Graph(
        findings=[
            _node(1, "finding", "LFI on https://app.example.test/download", {"vulnclass": "lfi"}),
            _node(2, "finding", "SQLi in login", {"vulnclass": "sqli", "host": "app.example.test"}),
            _node(3, "finding", "duplicate", {"vulnclass": "lfi", "status": "duplicate"}),
        ]
    )
    chains = chain_perceptor.perceive(graph)
    rules = {chain.rule_id for chain in chains}
    assert "lfi_to_secret_or_rce" in rules
    assert "sqli_to_auth_or_exec" in rules
    duplicate_hosts = [chain for chain in chains if chain.rule_id == "lfi_to_secret_or_rce"]
    assert len(duplicate_hosts) == 1
    rendered = chain_perceptor.render_block(chains)
    assert "[Unlocked chains" in rendered
    assert "lfi_to_secret_or_rce" in rendered


def test_surface_and_multi_account_and_capability_bridge_rules():
    held = _node(
        10,
        "fact",
        "capability held",
        {"subtype": "capability", "status": "held", "holder": "www-data", "verb": "read", "object": "/etc/passwd", "confidence": "observed", "verified": True},
    )
    required = _node(
        11,
        "fact",
        "capability required",
        {"subtype": "capability", "status": "required", "holder": "www-data", "verb": "write", "object": "webshell", "confidence": "inferred"},
    )
    api = _node(12, "fact", "GET /api/orders exposes order_id 42", {"confidence": "observed", "host": "api.example.test"})
    ai = _node(13, "fact", "MCP tools/list and RAG endpoint on api.example.test", {"confidence": "observed"})
    graph = _Graph(facts=[held, required, api, ai])
    chains = chain_perceptor.perceive(graph, credentials=[{"domain": "api.example.test", "username": "a"}, {"domain": "api.example.test", "username": "b"}])
    rules = {chain.rule_id for chain in chains}
    assert "capability_bridge" in rules
    assert "multi_account_bola_matrix" in rules
    assert "ai_surface_oob_chain" in rules
    bridge = next(chain for chain in chains if chain.rule_id == "capability_bridge")
    assert bridge.priority == 95
    assert 10 in bridge.evidence_node_ids and 11 in bridge.evidence_node_ids


def test_open_intent_and_inferred_facts_do_not_unlock_chains():
    fact = _node(20, "fact", "MCP chat completion endpoint", {"confidence": "inferred"})
    open_intent = _node(21, "intent", "test AI/RAG/MCP prompt injection on api.example.test", state="open")
    graph = _Graph(facts=[fact], findings=[_node(22, "finding", "SQLi login", {"vulnclass": "sqli", "host": "app.example.test"})], intents=[open_intent])
    chains = chain_perceptor.perceive(graph)
    assert all(chain.rule_id != "ai_surface_oob_chain" for chain in chains)
    assert any(chain.rule_id == "sqli_to_auth_or_exec" for chain in chains)


def test_chain_candidate_provider_is_registered_and_planner_emits_tuple():
    assert "chains" in [provider.name for provider in default_providers()]
    graph = _Graph(findings=[_node(30, "finding", "LFI /download on app.example.test", {"vulnclass": "lfi"})])
    assets = SimpleNamespace(list=lambda kind=None: [SimpleNamespace(value="app.example.test", asset_id=5)])

    class _Planner:
        def __init__(self):
            self.graph = graph
            self.assets = assets

        def _chain_credentials(self):
            return []

    out = planner_core.Planner._chain_candidates(_Planner())
    assert out and out[0][0].startswith("chain ")
    assert out[0][1] == [5]
    assert out[0][2] == [30]
    assert out[0][3] == 90
