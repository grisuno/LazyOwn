"""Bedrock gateway helpers for the Anthropic-compatible backend.

AWS Bedrock only speaks its own InvokeModel dialect, so a gateway in
front of it adapts Anthropic Messages requests. This module owns the
pure pieces of that contract natively:

- :func:`parse_gateway_headers` - newline-separated custom headers with
  field-name/value validation, a reserved-header denylist, duplicate
  rejection and hard caps (8 KiB raw, 20 headers).
- :func:`validate_gateway` - HTTPS-only base URL (HTTP tolerated on
  loopback), bearer token, model id and header parsing in one verdict.
- :func:`gateway_config` - the same from ``payload.json`` keys
  ``bedrock_gateway_url``, ``bedrock_gateway_token``,
  ``bedrock_gateway_model`` and ``bedrock_gateway_headers``.
- :func:`invoke_url` / :func:`invoke_body` - Bedrock InvokeModel path and
  body adaptation (drop ``stream``/``model``, pin ``anthropic_version``).
- :func:`iter_eventstream` - AWS eventstream frame decoding for the
  streaming answer (prelude/message CRC framing, payload only).

``modules.llm_factory`` consumes the config: when a gateway URL is set,
the Anthropic backend points at it with the parsed headers and the
token as its API key.
"""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

MAX_HEADERS_RAW = 8192
MAX_HEADERS = 20
ANTHROPIC_VERSION = "bedrock-2023-05-31"
EVENTSTREAM_PRELUDE_LEN = 12
EVENTSTREAM_TRAILER_LEN = 4

RESERVED_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "host",
        "x-api-key",
        "content-type",
        "accept",
        "content-length",
        "transfer-encoding",
        "connection",
        "proxy-connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "cookie",
        "anthropic-version",
        "x-amzn-bedrock-accept",
        "x-amzn-bedrock-content-type",
    }
)

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class BedrockGatewayError(Exception):
    """Raised when the Bedrock gateway configuration is invalid."""


@dataclass(frozen=True)
class GatewayConfig:
    """Validated Bedrock gateway settings.

    Attributes:
        base_url: Gateway base URL without query or fragment.
        token: Bearer token used as the Anthropic API key.
        model: Bedrock model id.
        headers: Canonical custom headers.
    """

    base_url: str
    token: str
    model: str
    headers: dict[str, str] = field(default_factory=dict)


def valid_header_value(value: str) -> bool:
    """Return whether a header value is non-empty and printable.

    Args:
        value: Candidate header value.

    Returns:
        True when every byte is printable ASCII/UTF-8 without controls.
    """
    if not value:
        return False
    return all(ord(ch) >= 0x20 and ord(ch) != 0x7F for ch in value)


def _canonical(name: str) -> str:
    """Canonicalise a header name (HTTP token casing)."""
    return "-".join(part.capitalize() for part in name.lower().split("-"))


def parse_gateway_headers(raw: str) -> dict[str, str]:
    """Parse newline-separated gateway headers.

    Args:
        raw: ``Name: value`` lines, possibly CRLF.

    Returns:
        Canonical header mapping.

    Raises:
        BedrockGatewayError: On oversized input, bad names/values,
            reserved or duplicate headers.
    """
    raw = raw or ""
    if len(raw) > MAX_HEADERS_RAW:
        raise BedrockGatewayError("custom headers exceed 8 KiB")
    headers: dict[str, str] = {}
    for line in raw.split("\n"):
        line = line.removesuffix("\r")
        if not line.strip():
            continue
        if len(headers) >= MAX_HEADERS:
            raise BedrockGatewayError("too many custom headers")
        name, sep, value = line.partition(":")
        name, value = name.strip(), value.strip()
        if not sep or not _HEADER_NAME_RE.match(name) or not valid_header_value(value):
            raise BedrockGatewayError("invalid custom header")
        if name.lower() in RESERVED_HEADERS:
            raise BedrockGatewayError(f"custom header {name!r} is reserved")
        canonical = _canonical(name)
        if canonical in headers:
            raise BedrockGatewayError(f"duplicate custom header {canonical!r}")
        headers[canonical] = value
    return headers


def validate_gateway(base_url: str, token: str, model: str, headers: str = "") -> GatewayConfig:
    """Validate the gateway URL, token, model and headers together.

    Args:
        base_url: Gateway base URL.
        token: Bearer token (becomes the Anthropic API key).
        model: Bedrock model id.
        headers: Newline-separated custom headers.

    Returns:
        The validated :class:`GatewayConfig`.

    Raises:
        BedrockGatewayError: When any component is invalid.
    """
    base_url = (base_url or "").strip()
    parsed = urlparse(base_url)
    loopback = parsed.hostname in _LOOPBACK_HOSTS
    if (
        not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.scheme not in ("https", "http")
        or (parsed.scheme == "http" and not loopback)
    ):
        raise BedrockGatewayError("Bedrock gateway requires an HTTPS base URL (HTTP only for localhost)")
    token = (token or "").strip()
    if not valid_header_value(token):
        raise BedrockGatewayError("Bedrock gateway requires a bearer token")
    model = (model or "").strip()
    if not model or any(ch in model for ch in "?#\r\n"):
        raise BedrockGatewayError("Bedrock gateway requires a valid model ID")
    return GatewayConfig(base_url=base_url, token=token, model=model, headers=parse_gateway_headers(headers))


def gateway_config(values: Mapping[str, Any] | None = None) -> GatewayConfig | None:
    """Resolve the gateway config from payload-style values.

    Args:
        values: Mapping with ``bedrock_gateway_*`` keys.

    Returns:
        The validated config, or ``None`` when no gateway URL is set.

    Raises:
        BedrockGatewayError: When a URL is set but the config is invalid.
    """
    values = values or {}
    url = str(values.get("bedrock_gateway_url", "") or "").strip()
    if not url:
        return None
    return validate_gateway(
        url,
        str(values.get("bedrock_gateway_token", "") or ""),
        str(values.get("bedrock_gateway_model", "") or ""),
        str(values.get("bedrock_gateway_headers", "") or ""),
    )


def invoke_url(base_url: str, model: str) -> str:
    """Build the Bedrock InvokeModel URL for a model.

    Args:
        base_url: Gateway base URL (path prefix preserved).
        model: Model id.

    Returns:
        ``<base>/model/<model>/invoke``.
    """
    return f"{base_url.rstrip('/')}/model/{model.strip('/')}/invoke"


def invoke_body(messages_body: Mapping[str, Any]) -> dict[str, Any]:
    """Adapt an Anthropic Messages body to Bedrock InvokeModel.

    Args:
        messages_body: Anthropic Messages request body.

    Returns:
        A copy without ``stream``/``model`` and with ``anthropic_version``.
    """
    body = {key: value for key, value in dict(messages_body).items() if key not in ("stream", "model")}
    body["anthropic_version"] = ANTHROPIC_VERSION
    return body


def iter_eventstream(data: bytes) -> Iterator[bytes]:
    """Yield the payloads of AWS eventstream frames.

    Args:
        data: Raw eventstream bytes.

    Yields:
        Each frame payload; truncated or malformed frames end the stream
        silently (the caller keeps what was decoded so far).
    """
    offset = 0
    total = len(data)
    while offset + EVENTSTREAM_PRELUDE_LEN + EVENTSTREAM_TRAILER_LEN <= total:
        total_len, headers_len = struct.unpack_from(">II", data, offset)
        if total_len < EVENTSTREAM_PRELUDE_LEN + EVENTSTREAM_TRAILER_LEN or offset + total_len > total:
            return
        payload_start = offset + EVENTSTREAM_PRELUDE_LEN + headers_len
        payload_end = offset + total_len - EVENTSTREAM_TRAILER_LEN
        if payload_start > payload_end:
            return
        yield data[payload_start:payload_end]
        offset += total_len


def decode_events(data: bytes) -> list[dict[str, Any]]:
    """Decode eventstream payloads as JSON objects.

    Args:
        data: Raw eventstream bytes.

    Returns:
        Decoded payloads that parse as JSON objects, in wire order.
    """
    events = []
    for payload in iter_eventstream(data):
        try:
            item = json.loads(payload.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
    return events


__all__ = [
    "ANTHROPIC_VERSION",
    "BedrockGatewayError",
    "GatewayConfig",
    "RESERVED_HEADERS",
    "decode_events",
    "gateway_config",
    "invoke_body",
    "invoke_url",
    "iter_eventstream",
    "parse_gateway_headers",
    "valid_header_value",
    "validate_gateway",
]
