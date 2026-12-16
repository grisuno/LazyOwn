"""Tests for the native Bedrock gateway helpers."""

from __future__ import annotations

import json
import struct
import zlib

import pytest

from modules import bedrock_gateway as gateway
from modules.llm_factory import LLMBackendUnavailableError, _build_anthropic


def _frame(payload: bytes) -> bytes:
    """Build one AWS eventstream frame (headers empty)."""
    headers = b""
    total = 12 + len(headers) + len(payload) + 4
    prelude = struct.pack(">II", total, len(headers))
    body = prelude + struct.pack(">I", zlib.crc32(prelude) & 0xFFFFFFFF) + headers + payload
    return body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def test_parse_headers_accepts_crlf_and_canonicalises() -> None:
    headers = gateway.parse_gateway_headers("x-team: red\r\nX-Note: hello\n")
    assert headers == {"X-Team": "red", "X-Note": "hello"}


@pytest.mark.parametrize(
    "raw",
    [
        "Authorization: bearer x",
        "Cookie: session=1",
        "x-a: 1\nX-A: 2",
        "Bad Name: x",
        "X-Empty:",
        "X-Ctl: bad\x01value",
        "\n".join(f"X-H{i}: v" for i in range(21)),
    ],
)
def test_parse_headers_rejects(raw: str) -> None:
    with pytest.raises(gateway.BedrockGatewayError):
        gateway.parse_gateway_headers(raw)


def test_parse_headers_caps_raw_size() -> None:
    with pytest.raises(gateway.BedrockGatewayError):
        gateway.parse_gateway_headers("X-Long: " + "a" * gateway.MAX_HEADERS_RAW)


def test_validate_gateway_accepts_https_and_loopback_http() -> None:
    config = gateway.validate_gateway("https://gw.example/base", "tok", "m1", "X-Team: red")
    assert config.base_url == "https://gw.example/base"
    assert config.headers == {"X-Team": "red"}
    assert gateway.validate_gateway("http://127.0.0.1:8787", "tok", "m1").model == "m1"
    assert gateway.validate_gateway("http://localhost:8787", "tok", "m1").token == "tok"


@pytest.mark.parametrize(
    ("url", "token", "model"),
    [
        ("http://remote.example", "tok", "m1"),
        ("https://user:pass@gw.example", "tok", "m1"),
        ("https://gw.example?q=1", "tok", "m1"),
        ("ftp://gw.example", "tok", "m1"),
        ("https://gw.example", "", "m1"),
        ("https://gw.example", "tok\x01", "m1"),
        ("https://gw.example", "tok", "m1?\n"),
    ],
)
def test_validate_gateway_rejects(url: str, token: str, model: str) -> None:
    with pytest.raises(gateway.BedrockGatewayError):
        gateway.validate_gateway(url, token, model)


def test_gateway_config_reads_payload() -> None:
    assert gateway.gateway_config({}) is None
    config = gateway.gateway_config(
        {
            "bedrock_gateway_url": "https://gw.example",
            "bedrock_gateway_token": "tok",
            "bedrock_gateway_model": "m1",
            "bedrock_gateway_headers": "X-Team: red",
        }
    )
    assert config is not None
    assert config.headers == {"X-Team": "red"}


def test_factory_builds_gateway_backed_anthropic(monkeypatch) -> None:
    captured: dict = {}

    class FakeModel:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("modules.llm_factory.AnthropicModel", FakeModel)
    _build_anthropic(
        {
            "bedrock_gateway_url": "https://gw.example",
            "bedrock_gateway_token": "tok",
            "bedrock_gateway_model": "m1",
            "bedrock_gateway_headers": "X-Team: red",
        }
    )
    assert captured == {
        "api_key": "tok",
        "model": "m1",
        "base_url": "https://gw.example",
        "default_headers": {"X-Team": "red"},
    }


def test_factory_rejects_invalid_gateway() -> None:
    with pytest.raises(LLMBackendUnavailableError):
        _build_anthropic({"bedrock_gateway_url": "http://remote.example"})


def test_invoke_url_keeps_path_prefix() -> None:
    assert gateway.invoke_url("https://gw.example/base/", "anthropic.claude") == (
        "https://gw.example/base/model/anthropic.claude/invoke"
    )


def test_invoke_body_adapts_messages_request() -> None:
    body = gateway.invoke_body({"model": "m", "stream": True, "messages": [], "max_tokens": 5})
    assert body == {"messages": [], "max_tokens": 5, "anthropic_version": gateway.ANTHROPIC_VERSION}


def test_iter_eventstream_decodes_frames() -> None:
    data = _frame(json.dumps({"type": "message_start"}).encode()) + _frame(
        json.dumps({"type": "content_block_delta"}).encode()
    )
    events = gateway.decode_events(data)
    assert [event["type"] for event in events] == ["message_start", "content_block_delta"]


def test_iter_eventstream_stops_on_truncated_frame() -> None:
    data = _frame(b'{"type": "message_start"}')
    assert list(gateway.iter_eventstream(data[:-4])) == []
    assert list(gateway.iter_eventstream(b"\x00\x00")) == []
