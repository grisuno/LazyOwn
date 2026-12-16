"""Native ScopeSentry sync for the LazyOwn asset graph.

ScopeSentry is an attack-surface-management platform that exposes its
asset inventory over an HTTP MCP transport (JSON-RPC 2.0 with an
``X-API-Key`` header). This module implements the client natively - no
third-party SDK - so the auto loop, the CLI and the C2 can fuse ASM
assets into the shared :class:`modules.loop.state.AssetGraph`:

- :func:`rpc` speaks JSON-RPC over HTTP (plain JSON or SSE framed).
- :func:`list_tools` / :func:`call_tool` drive the MCP tool surface.
- :func:`asset_entries` normalises one ScopeSentry record into graph
  entries (ip, subdomain, url, service) with bounded metadata.
- :func:`import_records` inserts them through ``AssetGraph.insert`` so
  the per-task scope gate and the global blocklist still apply.
- :func:`sync` fetches assets with one tool call and imports them.

Configuration lives in ``payload.json``: ``scopesentry_url``,
``scopesentry_api_key`` and ``scopesentry_tool`` (default
``search_asset``). The API key is only ever sent as a header and never
appears in errors or metadata.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import requests

JSONRPC_VERSION = "2.0"
DEFAULT_TIMEOUT_SEC = 20.0
DEFAULT_TOOL = "search_asset"
MAX_VALUE_LEN = 512
MAX_META_LEN = 200
MAX_ERROR_TEXT = 200

IP_FIELDS = ("ip", "address", "host", "ip_address")
DOMAIN_FIELDS = ("domain", "hostname", "fqdn", "host")
URL_FIELDS = ("url", "endpoint")
PORT_FIELDS = ("port",)
META_FIELDS = (
    "id",
    "asset_id",
    "company",
    "company_id",
    "source",
    "protocol",
    "service",
    "product",
    "title",
    "status",
    "updated_at",
)

_HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class ScopeSentryError(Exception):
    """Raised when the ScopeSentry endpoint cannot be reached or answers badly."""


@dataclass(frozen=True)
class SentryConfig:
    """Resolved ScopeSentry connection settings.

    Attributes:
        url: Base HTTP(S) URL of the ScopeSentry MCP endpoint.
        api_key: API key sent as the ``X-API-Key`` header (never logged).
        tool: MCP tool used to search assets.
        timeout_sec: Per-request timeout in seconds.
    """

    url: str
    api_key: str = ""
    tool: str = DEFAULT_TOOL
    timeout_sec: float = DEFAULT_TIMEOUT_SEC


def sentry_config(values: Mapping[str, Any] | None = None) -> SentryConfig:
    """Build a config from payload-style values.

    Args:
        values: Mapping with ``scopesentry_url``, ``scopesentry_api_key``
            and optional ``scopesentry_tool``/``scopesentry_timeout``.

    Returns:
        The resolved :class:`SentryConfig` (url may be empty when unset).

    Raises:
        ScopeSentryError: If the timeout value is not a positive number.
    """
    values = values or {}
    timeout_raw = values.get("scopesentry_timeout", DEFAULT_TIMEOUT_SEC)
    try:
        timeout = float(timeout_raw)
    except (TypeError, ValueError) as exc:
        raise ScopeSentryError("scopesentry_timeout must be a number") from exc
    if timeout <= 0:
        raise ScopeSentryError("scopesentry_timeout must be positive")
    return SentryConfig(
        url=str(values.get("scopesentry_url", "") or "").strip(),
        api_key=str(values.get("scopesentry_api_key", "") or ""),
        tool=str(values.get("scopesentry_tool", "") or DEFAULT_TOOL).strip() or DEFAULT_TOOL,
        timeout_sec=timeout,
    )


def validate_url(url: str) -> str:
    """Validate and normalise the ScopeSentry endpoint URL.

    Args:
        url: Candidate URL.

    Returns:
        The stripped URL.

    Raises:
        ScopeSentryError: If the URL is empty, has a non-HTTP scheme,
            embedded credentials, whitespace or no host.
    """
    url = (url or "").strip()
    if not url:
        raise ScopeSentryError("scopesentry_url is not configured")
    if any(ch.isspace() for ch in url):
        raise ScopeSentryError("scopesentry_url contains whitespace")
    parsed = requests.utils.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ScopeSentryError("scopesentry_url must use http or https")
    if not parsed.netloc or not parsed.hostname:
        raise ScopeSentryError("scopesentry_url has no host")
    if parsed.username or parsed.password:
        raise ScopeSentryError("scopesentry_url must not embed credentials")
    return url


def _json_payload(text: str) -> Any:
    """Parse a JSON body or the first JSON chunk of an SSE stream.

    Args:
        text: Raw response body.

    Returns:
        The decoded value, or ``None`` when nothing parses.
    """
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        pass
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        chunk = line[len("data:") :].strip()
        try:
            return json.loads(chunk)
        except (TypeError, ValueError):
            continue
    return None


def rpc(config: SentryConfig, method: str, params: Mapping[str, Any] | None = None, request_id: int = 1) -> Any:
    """Send one JSON-RPC request to the ScopeSentry MCP endpoint.

    Args:
        config: Connection settings.
        method: JSON-RPC method (``initialize``, ``tools/list``, ``tools/call``).
        params: Optional method parameters.
        request_id: JSON-RPC request id.

    Returns:
        The ``result`` member of the response.

    Raises:
        ScopeSentryError: On transport failure, non-200 status, invalid
            body or a JSON-RPC error object.
    """
    url = validate_url(config.url)
    body: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "id": request_id, "method": method}
    if params is not None:
        body["params"] = dict(params)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if config.api_key:
        headers["X-API-Key"] = config.api_key
    try:
        response = requests.post(url, json=body, headers=headers, timeout=config.timeout_sec)
    except requests.RequestException as exc:
        raise ScopeSentryError(f"scopesentry request failed: {exc.__class__.__name__}") from exc
    if response.status_code != 200:
        raise ScopeSentryError(f"scopesentry HTTP {response.status_code}")
    data = _json_payload(response.text)
    if not isinstance(data, dict):
        raise ScopeSentryError("scopesentry returned an invalid JSON-RPC response")
    error = data.get("error")
    if error:
        raise ScopeSentryError(f"scopesentry RPC error: {str(error)[:MAX_ERROR_TEXT]}")
    return data.get("result")


def _content_text(result: Mapping[str, Any]) -> str:
    """Join the text of every MCP content item."""
    parts = []
    for item in result.get("content") or []:
        if isinstance(item, Mapping) and isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "\n".join(parts)


def _content_value(result: Any) -> Any:
    """Decode a MCP tool result into JSON when possible."""
    if not isinstance(result, Mapping):
        return result
    text = _content_text(result)
    if not text:
        return result.get("structuredContent", result)
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


def list_tools(config: SentryConfig) -> list[dict[str, Any]]:
    """List the tools exposed by the ScopeSentry MCP endpoint."""
    result = rpc(config, "tools/list")
    tools = result.get("tools") if isinstance(result, Mapping) else None
    return [tool for tool in tools or [] if isinstance(tool, dict)]


def call_tool(config: SentryConfig, name: str, arguments: Mapping[str, Any] | None = None) -> Any:
    """Call one MCP tool and decode its result.

    Args:
        config: Connection settings.
        name: Tool name.
        arguments: Tool arguments.

    Returns:
        Decoded tool output (JSON when the text content parses).

    Raises:
        ScopeSentryError: If the endpoint reports ``isError``.
    """
    result = rpc(config, "tools/call", {"name": name, "arguments": dict(arguments or {})})
    if isinstance(result, Mapping) and result.get("isError"):
        detail = _content_text(result)[:MAX_ERROR_TEXT]
        raise ScopeSentryError(f"scopesentry tool {name} failed: {detail}")
    return _content_value(result)


def asset_entries(record: Any) -> list[tuple[str, str, dict[str, Any]]]:
    """Normalise one ScopeSentry asset record into graph entries.

    Args:
        record: One asset mapping from the ASM tool output.

    Returns:
        ``(kind, value, meta)`` tuples accepted by ``AssetGraph.insert``
        (empty when the record carries nothing usable).
    """
    if not isinstance(record, Mapping):
        return []
    meta: dict[str, Any] = {}
    for field in META_FIELDS:
        value = record.get(field)
        if isinstance(value, (str, int, float, bool)) and str(value).strip():
            meta[field] = str(value)[:MAX_META_LEN]
    entries: list[tuple[str, str, dict[str, Any]]] = []
    ip = ""
    for field in IP_FIELDS:
        raw = record.get(field)
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            ip = str(ipaddress.ip_address(raw.strip()))
        except ValueError:
            continue
        break
    domain = ""
    for field in DOMAIN_FIELDS:
        raw = record.get(field)
        if not isinstance(raw, str):
            continue
        candidate = raw.strip().lower().rstrip(".")
        if _HOSTNAME_RE.match(candidate) and not candidate.replace(".", "").isdigit():
            domain = candidate
            break
    for field in URL_FIELDS:
        raw = record.get(field)
        if not isinstance(raw, str):
            continue
        candidate = raw.strip()
        parsed = requests.utils.urlparse(candidate)
        if parsed.scheme in ("http", "https") and parsed.netloc and len(candidate) <= MAX_VALUE_LEN:
            entries.append(("url", candidate, dict(meta)))
    if ip:
        entries.append(("ip", ip, dict(meta)))
    if domain:
        entries.append(("subdomain", domain, dict(meta)))
    port_raw = record.get(PORT_FIELDS[0]) if PORT_FIELDS else None
    try:
        port = int(port_raw)
    except (TypeError, ValueError):
        port = 0
    if ip and 0 < port < 65536:
        protocol = str(record.get("protocol") or "tcp").strip().lower()[:16] or "tcp"
        service = str(record.get("service") or "").strip()
        value = f"{ip}:{port}/{protocol}"
        if service:
            value = f"{value} ({service[:32]})"
        entries.append(("service", value[:MAX_VALUE_LEN], dict(meta)))
    deduped: list[tuple[str, str, dict[str, Any]]] = []
    seen: set[tuple[str, str]] = set()
    for kind, value, item_meta in entries:
        key = (kind, value)
        if key in seen:
            continue
        seen.add(key)
        deduped.append((kind, value, item_meta))
    return deduped


def import_records(graph: Any, records: list[Any], task_id: str = "") -> dict[str, int]:
    """Insert ScopeSentry records into an asset graph.

    Args:
        graph: ``AssetGraph``-compatible object with ``nodes``,
            ``dedupe_key`` and ``insert``.
        records: Asset records from the ASM tool.
        task_id: Optional loop task id so the per-task scope gate applies.

    Returns:
        Counters ``records``, ``inserted``, ``existing`` and ``rejected``.
    """
    summary = {"records": 0, "inserted": 0, "existing": 0, "rejected": 0}
    for record in records:
        summary["records"] += 1
        entries = asset_entries(record)
        if not entries:
            summary["rejected"] += 1
            continue
        for kind, value, meta in entries:
            node = getattr(graph, "nodes", {})
            key = graph.dedupe_key(kind, value)
            exists = any(item.dedupe_key == key for item in node.values())
            try:
                graph.insert(kind, value, meta=meta, task_id=task_id)
            except (TypeError, ValueError):
                summary["rejected"] += 1
                continue
            summary["inserted" if not exists else "existing"] += 1
    return summary


def _records_from(value: Any) -> list[Any]:
    """Extract the asset list from a tool answer."""
    if isinstance(value, list):
        return value
    if isinstance(value, Mapping):
        for key in ("assets", "data", "items", "results", "records"):
            items = value.get(key)
            if isinstance(items, list):
                return items
    return []


def sync(
    config: SentryConfig,
    graph: Any,
    tool: str = "",
    arguments: Mapping[str, Any] | None = None,
    task_id: str = "",
) -> dict[str, Any]:
    """Fetch ASM assets from ScopeSentry and import them into the graph.

    Args:
        config: Connection settings.
        graph: ``AssetGraph``-compatible destination.
        tool: MCP tool to call (defaults to ``config.tool``).
        arguments: Tool arguments (filters, pagination).
        task_id: Optional loop task id for scope gating.

    Returns:
        The import counters plus ``tool`` and ``fetched``.

    Raises:
        ScopeSentryError: If the endpoint fails; import counters are lost.
    """
    tool = (tool or config.tool or DEFAULT_TOOL).strip() or DEFAULT_TOOL
    answer = call_tool(config, tool, arguments)
    records = _records_from(answer)
    summary = import_records(graph, records, task_id=task_id)
    summary["fetched"] = len(records)
    summary["tool"] = tool
    return summary


__all__ = [
    "DEFAULT_TOOL",
    "SentryConfig",
    "ScopeSentryError",
    "asset_entries",
    "call_tool",
    "import_records",
    "list_tools",
    "rpc",
    "sentry_config",
    "sync",
    "validate_url",
]
