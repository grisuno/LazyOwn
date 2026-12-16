"""Tests for provider session affinity scopes and the bounded router."""

from __future__ import annotations

import pytest

from modules import session_affinity as sa


@pytest.fixture()
def config(monkeypatch):
    """Install an orchestrator affinity section for one test."""

    def _set(**values):
        base = {
            "enabled": True,
            "header": "",
            "header_mode": "auto",
            "recovery_mode": "off",
            "prompt_cache_key": "off",
            "ttl_sec": 60.0,
        }
        base.update(values)
        monkeypatch.setattr("modules.orchestrator_config.affinity_config", lambda: base)

    return _set


def test_scope_off_by_default():
    with sa.affinity_scope("t1:1"):
        assert sa.affinity_headers() == {}
        assert sa.affinity_kwargs() == {}


def test_auto_header_uses_default_name(config):
    config()
    with sa.affinity_scope("t1:1"):
        assert sa.affinity_headers() == {"x-session-affinity": "t1:1"}


def test_custom_header_validated(config):
    config(header_mode="custom", header="X-Lazy-Session")
    with sa.affinity_scope("t1:1"):
        assert "X-Lazy-Session" in sa.affinity_headers()
    config(header_mode="custom", header="Authorization")
    with sa.affinity_scope("t1:1"):
        assert sa.affinity_headers() == {}


def test_prompt_cache_key_session_mode(config):
    config(header_mode="off", prompt_cache_key="session")
    with sa.affinity_scope("t1:1"):
        assert sa.affinity_kwargs() == {"extra_body": {"prompt_cache_key": "t1:1"}}


def test_validate_header_rejects_forbidden_and_invalid():
    assert sa.validate_header(" X-Lazy-Session ") == "X-Lazy-Session"
    with pytest.raises(ValueError):
        sa.validate_header("Authorization")
    with pytest.raises(ValueError):
        sa.validate_header("bad header")


def test_router_is_stable_bounded_and_rotatable():
    now = [0.0]
    router = sa.AffinityRouter(max_bindings=2, idle_ttl_sec=10.0, clock=lambda: now[0])
    assert router.session_id("a") == "a"
    rotated = router.rotate("a", previous="a")
    assert rotated != "a"
    assert router.session_id("a") == rotated
    assert router.rotate("a", previous="a") == rotated
    router.rotate("b", previous="b")
    router.rotate("c", previous="c")
    assert router.bindings() == 2
    now[0] = 100.0
    assert router.session_id("b") == "b"


def test_llm_pool_scopes_member_calls(config, tmp_path, monkeypatch):
    config()
    from modules.loop import llm_pool, paths

    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    seen: dict = {}

    def fake_complete(model_spec, prompt, max_tokens=800, temperature=None):
        seen.update(sa.affinity_headers())
        return "ok"

    monkeypatch.setattr("modules.llm_factory.complete", fake_complete)
    pool = llm_pool.LlmPool()
    out = pool.complete(
        "hello",
        members=[{"name": "m", "model": "groq:x"}],
        task_id="t1",
        intent_id=4,
        honor_routing=False,
    )
    assert out == "ok"
    assert seen == {"x-session-affinity": "t1:4"}


def test_preview_reports_policy_and_header_error(config):
    config(header_mode="custom", header="Authorization")
    data = sa.preview("t9:3")
    assert data["enabled"] is True
    assert data["header"] == ""
    assert "cannot replace" in data["header_error"]
    config(header_mode="auto")
    data = sa.preview("t9:3")
    assert data["header"] == sa.DEFAULT_HEADER
    assert data["sample_session_id"] == "t9:3"
    assert data["request_kwargs"]["headers"] == {sa.DEFAULT_HEADER: "t9:3"}
