"""Swarm role routing integration: task chain floor/filter and pool ordering."""

from __future__ import annotations

import pytest

from modules.loop import swarm_roles


class _Store:
    def __init__(self, members: list[dict]) -> None:
        self._members = members

    def llm_state(self, task_id: str) -> dict:
        return {"members": list(self._members), "active": 0, "rotate": False, "exhausted": []}


def _members() -> list[dict]:
    return [
        {"name": "small", "model": "llamacpp:qwen-4b", "priority": 9},
        {"name": "main", "model": "llamacpp:qwen-14b", "priority": 5},
    ]


@pytest.fixture()
def swarm_enabled(monkeypatch):
    import core.config as core_config

    monkeypatch.setattr(
        core_config,
        "load_payload",
        lambda *a, **k: {"orchestrator": {"swarm": {"enabled": True}}},
    )
    monkeypatch.setattr(swarm_roles, "CONFORMANCE_PATH", "/nonexistent.json")
    monkeypatch.setattr(swarm_roles, "_verb_matches", lambda intent, role: ())


def test_task_llm_chain_role_filters_and_respects_flag(swarm_enabled, monkeypatch):
    import modules.lazy_loop as loop

    store = _Store(_members())
    codegen = loop.task_llm_chain(store, "t1", role="codegen")
    assert [m["name"] for m in codegen] == ["main"]
    verifier = loop.task_llm_chain(store, "t1", role="verifier")
    assert {m["name"] for m in verifier} == {"small", "main"}
    unscoped = loop.task_llm_chain(store, "t1")
    assert {m["name"] for m in unscoped} == {"small", "main"}

    import core.config as core_config

    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {})
    disabled = loop.task_llm_chain(store, "t1", role="codegen")
    assert {m["name"] for m in disabled} == {"small", "main"}


def test_llm_pool_complete_role_orders_and_filters(swarm_enabled, monkeypatch):
    from modules.loop import llm_pool

    seen: list[str] = []

    def fake_complete(model_spec, prompt, max_tokens=0, temperature=None):
        seen.append(model_spec)
        return "ok"

    import modules.llm_factory as llm_factory

    monkeypatch.setattr(llm_factory, "complete", fake_complete)
    pool = llm_pool.LlmPool()
    monkeypatch.setattr(pool, "_health", None)
    out = pool.complete("enumerate smb", max_tokens=10, members=_members(), role="codegen")
    assert out == "ok"
    assert seen and seen[0] == "llamacpp:qwen-14b"
