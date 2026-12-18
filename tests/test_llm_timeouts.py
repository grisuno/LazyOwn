"""Bounded response-header and stream-idle timeout contracts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from modules import llm_timeouts


def test_duration_parsing_defaults_and_invalid_values(monkeypatch):
    for name in (
        llm_timeouts.ENV_CONNECT_TIMEOUT,
        llm_timeouts.ENV_RESPONSE_HEADER_TIMEOUT,
        llm_timeouts.ENV_STREAM_IDLE_TIMEOUT,
    ):
        monkeypatch.delenv(name, raising=False)
    assert llm_timeouts.connect_timeout() == llm_timeouts.DEFAULT_CONNECT_TIMEOUT_SEC
    assert llm_timeouts.response_header_timeout() == llm_timeouts.DEFAULT_RESPONSE_HEADER_TIMEOUT_SEC
    assert llm_timeouts.stream_idle_timeout() == llm_timeouts.DEFAULT_STREAM_IDLE_TIMEOUT_SEC

    monkeypatch.setenv(llm_timeouts.ENV_RESPONSE_HEADER_TIMEOUT, "45s")
    monkeypatch.setenv(llm_timeouts.ENV_STREAM_IDLE_TIMEOUT, "150ms")
    assert llm_timeouts.response_header_timeout() == 45.0
    assert llm_timeouts.stream_idle_timeout() == pytest.approx(0.15)
    assert llm_timeouts.request_timeout() == (
        llm_timeouts.DEFAULT_CONNECT_TIMEOUT_SEC,
        45.0,
    )

    for bad in ("0", "-5s", "not-a-duration", "nan", "inf"):
        monkeypatch.setenv(llm_timeouts.ENV_RESPONSE_HEADER_TIMEOUT, bad)
        assert llm_timeouts.response_header_timeout() == llm_timeouts.DEFAULT_RESPONSE_HEADER_TIMEOUT_SEC

    monkeypatch.setenv(llm_timeouts.ENV_RESPONSE_HEADER_TIMEOUT, "72h")
    assert llm_timeouts.response_header_timeout() == llm_timeouts.MAX_TIMEOUT_SEC


def test_parse_duration_accepts_suffixes_and_clamps():
    assert llm_timeouts.parse_duration("2m", 1.0) == 120.0
    assert llm_timeouts.parse_duration("1h", 1.0) == 3600.0
    assert llm_timeouts.parse_duration("250ms", 1.0) == pytest.approx(0.25)
    assert llm_timeouts.parse_duration(10, 1.0) == 10.0
    assert llm_timeouts.parse_duration("999999h", 1.0) == llm_timeouts.MAX_TIMEOUT_SEC
    assert llm_timeouts.parse_duration(None, 5.0) == 5.0


def test_stream_idle_timeout_reaches_nested_requests_socket():
    calls: list[float] = []

    class _Sock:
        def settimeout(self, value):
            calls.append(value)

    sock = _Sock()
    response = SimpleNamespace(
        raw=SimpleNamespace(
            _fp=SimpleNamespace(fp=SimpleNamespace(raw=SimpleNamespace(_sock=sock))),
            _connection=SimpleNamespace(sock=sock),
        )
    )
    assert llm_timeouts.apply_stream_idle_timeout(response, 2.5) is True
    assert calls and all(value == 2.5 for value in calls)


def test_llamacpp_chat_uses_bounded_request_timeout(monkeypatch):
    from modules import ai_model

    monkeypatch.setenv(llm_timeouts.ENV_CONNECT_TIMEOUT, "3s")
    monkeypatch.setenv(llm_timeouts.ENV_RESPONSE_HEADER_TIMEOUT, "45s")
    captured = {}

    class _Resp:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

    def _post(url, **kwargs):
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(ai_model.requests, "post", _post)
    model = ai_model.LlamaCppModel(model="local", host="http://127.0.0.1:8080")
    assert model.complete("sys", "user") == "ok"
    assert captured["timeout"] == (3.0, 45.0)


def test_ollama_stream_applies_idle_timeout_after_headers(monkeypatch):
    from modules import ai_model

    monkeypatch.setenv(llm_timeouts.ENV_RESPONSE_HEADER_TIMEOUT, "30s")
    monkeypatch.setenv(llm_timeouts.ENV_STREAM_IDLE_TIMEOUT, "2s")
    seen: dict = {}

    class _Resp:
        status_code = 200

        def iter_lines(self):
            yield b'{"response": "hello "}'
            yield b'{"response": "world"}'

    def _post(url, **kwargs):
        seen["post_timeout"] = kwargs.get("timeout")
        return _Resp()

    monkeypatch.setattr(ai_model.requests, "post", _post)
    monkeypatch.setattr(
        ai_model,
        "apply_stream_idle_timeout",
        lambda response, timeout=None: seen.setdefault("idle_called", timeout),
    )
    model = ai_model.OllamaModel(model="local", host="http://127.0.0.1:11434")
    assert "".join(model.stream_generate("hi")) == "hello world"
    assert seen["post_timeout"] == (llm_timeouts.DEFAULT_CONNECT_TIMEOUT_SEC, 30.0)
    assert seen["idle_called"] is None


def test_llm_client_timeout_is_bounded_by_response_header_setting(monkeypatch):
    from modules import llm_client

    monkeypatch.setenv(llm_timeouts.ENV_RESPONSE_HEADER_TIMEOUT, "45s")
    client = llm_client.LLMClient(timeout=600)
    assert client._request_timeout() == 45.0
    tighter = llm_client.LLMClient(timeout=30)
    assert tighter._request_timeout() == 30.0


def test_timeout_summary_and_sdk_timeout_when_supported():
    from modules import ai_model

    summary = llm_timeouts.timeout_summary()
    assert set(summary) == {"connect_sec", "response_header_sec", "stream_idle_sec"}

    class _Sdk:
        def __init__(self, api_key: str, timeout=None) -> None:
            self.api_key = api_key
            self.timeout = timeout

    client = ai_model._build_sdk_client(_Sdk, api_key="k")
    assert client.timeout == llm_timeouts.response_header_timeout()

    class _LegacySdk:
        def __init__(self, api_key: str) -> None:
            self.api_key = api_key

    legacy = ai_model._build_sdk_client(_LegacySdk, api_key="k")
    assert legacy.api_key == "k"
