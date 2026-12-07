"""Tests for the LLM router policy."""

from __future__ import annotations

from modules.loop import llm_router


def test_failover_classes_and_transient_retry():
    assert llm_router.classify_error("429 tokens per day exceeded") == llm_router.QUOTA
    assert llm_router.should_failover(llm_router.QUOTA) is True
    assert llm_router.should_failover(llm_router.TRANSIENT) is False
    assert llm_router.should_failover(llm_router.HARD) is True
    assert llm_router.should_failover(llm_router.UNKNOWN) is True
    assert llm_router.should_failover(llm_router.EMPTY) is True


def test_transient_429_is_not_quota():
    assert llm_router.classify_error("429 rate limit, try again later") == llm_router.TRANSIENT
    assert llm_router.classify_error("503 service unavailable") == llm_router.TRANSIENT


def test_auth_errors_are_hard():
    for text in ("401 unauthorized", "402 payment required", "403 forbidden", "404 model not found"):
        assert llm_router.classify_error(text) == llm_router.HARD


def test_breaker_ladder_is_1m_5m_30m():
    assert llm_router.breaker_tier(1) == 60.0
    assert llm_router.breaker_tier(2) == 300.0
    assert llm_router.breaker_tier(3) == 1800.0
    assert llm_router.breaker_tier(9) == 1800.0


def test_chain_advances_only_on_quota():
    assert llm_router.advance_chain(0, 3, llm_router.QUOTA) == 1
    assert llm_router.advance_chain(2, 3, llm_router.QUOTA) == 0
    assert llm_router.advance_chain(1, 3, llm_router.TRANSIENT) == 1


def test_stream_cannot_fail_over_after_first_delta():
    guard = llm_router.StreamGuard()
    assert guard.can_failover() is True
    guard.on_delta("partial")
    assert guard.can_failover() is False


def test_error_is_bounded_and_tokens_are_conservative():
    assert len(llm_router.sanitize_error("x" * 1000)) == 300
    assert llm_router.estimate_tokens("") == 0
    assert llm_router.estimate_tokens("abcd") == 2
