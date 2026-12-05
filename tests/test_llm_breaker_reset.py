"""Breaker reset contract for the shared LLM health registry."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from modules import lazy_loop, llm_pool


def test_reset_clears_parked_members(tmp_path: Path) -> None:
    path = tmp_path / "llm_health.json"
    with patch.object(llm_pool, "_health_path", return_value=path):
        registry = llm_pool.HealthRegistry()
        registry.report_failure("groq-cloud", "401 invalid api key")
        registry.report_failure("ollama-local", "connection refused")
        assert not registry.healthy("groq-cloud")
        assert registry.reset() == 2
        assert registry.healthy("groq-cloud")
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved["hard_trip"] == {}
        assert saved["failures"] == {}


def test_reset_single_member_keeps_others(tmp_path: Path) -> None:
    path = tmp_path / "llm_health.json"
    with patch.object(llm_pool, "_health_path", return_value=path):
        registry = llm_pool.HealthRegistry()
        registry.report_failure("groq-cloud", "401 invalid api key")
        registry.report_failure("openai", "401 invalid api key")
        assert registry.reset("groq-cloud") == 1
        assert registry.healthy("groq-cloud")
        assert not registry.healthy("openai")


def test_llm_pool_reset_health_delegates() -> None:
    class _Registry:
        def reset(self, member: str = "") -> int:
            return 7 if member == "groq-cloud" else 0

    pool = lazy_loop.LlmPool.__new__(lazy_loop.LlmPool)
    pool._health = _Registry()
    assert pool.reset_health("groq-cloud") == 7
    assert pool.reset_health("unknown") == 0
