"""Tests for the native ScopeSentry MCP sync client."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from modules import scopesentry_sync as sentry


class _Stub:
    """Tiny HTTP stub answering queued JSON-RPC responses."""

    def __init__(self) -> None:
        self.responses: list[tuple[int, str, str]] = []
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                stub.requests.append(json.loads(self.rfile.read(length)))
                stub.headers.append(dict(self.headers))
                status, body, ctype = stub.responses.pop(0)
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"

    def push(self, payload, status: int = 200, ctype: str = "application/json") -> None:
        body = payload if isinstance(payload, str) else json.dumps(payload)
        self.responses.append((status, body, ctype))

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Graph:
    """AssetGraph stand-in with dedupe and a blocking rule."""

    def __init__(self) -> None:
        self.nodes: dict[int, SimpleNamespace] = {}

    def dedupe_key(self, kind: str, value: str, parent_id: int = 0) -> str:
        return f"{kind}:{parent_id}:{value}"

    def insert(self, kind, value, parent_id=0, meta=None, task_id=""):
        if value == "blocked.example":
            raise ValueError("out of scope")
        key = self.dedupe_key(kind, value, parent_id)
        for node in self.nodes.values():
            if node.dedupe_key == key:
                return node
        node = SimpleNamespace(asset_id=len(self.nodes) + 1, dedupe_key=key, meta=dict(meta or {}))
        self.nodes[node.asset_id] = node
        return node


@pytest.fixture
def stub():
    server = _Stub()
    yield server
    server.close()


def _config(server: _Stub, key: str = "secret-key") -> sentry.SentryConfig:
    return sentry.SentryConfig(url=server.url, api_key=key, timeout_sec=5)


def test_sentry_config_reads_values() -> None:
    config = sentry.sentry_config({"scopesentry_url": " http://h:1 ", "scopesentry_api_key": "k"})
    assert config.url == "http://h:1"
    assert config.api_key == "k"
    assert config.tool == sentry.DEFAULT_TOOL


def test_sentry_config_rejects_bad_timeout() -> None:
    with pytest.raises(sentry.ScopeSentryError):
        sentry.sentry_config({"scopesentry_timeout": "soon"})
    with pytest.raises(sentry.ScopeSentryError):
        sentry.sentry_config({"scopesentry_timeout": 0})


@pytest.mark.parametrize("url", ["http://127.0.0.1:8787", "https://asm.local/mcp"])
def test_validate_url_accepts_http(url: str) -> None:
    assert sentry.validate_url(url) == url


@pytest.mark.parametrize("url", ["", "ftp://x", "http://", "http://user:pass@h", "http://h/a b"])
def test_validate_url_rejects_bad(url: str) -> None:
    with pytest.raises(sentry.ScopeSentryError):
        sentry.validate_url(url)


def test_rpc_posts_jsonrpc_with_api_key(stub: _Stub) -> None:
    stub.push({"jsonrpc": "2.0", "id": 7, "result": {"ok": True}})
    result = sentry.rpc(_config(stub), "tools/list", {"cursor": "a"}, request_id=7)
    assert result == {"ok": True}
    body = stub.requests[0]
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == 7
    assert body["method"] == "tools/list"
    assert body["params"] == {"cursor": "a"}
    assert stub.headers[0]["X-API-Key"] == "secret-key"


def test_rpc_parses_sse_framing(stub: _Stub) -> None:
    stub.push(
        'event: message\ndata: {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}\n\n',
        ctype="text/event-stream",
    )
    assert sentry.rpc(_config(stub), "tools/list") == {"tools": []}


def test_rpc_errors_never_leak_the_key(stub: _Stub) -> None:
    stub.push({"detail": "boom"}, status=500)
    with pytest.raises(sentry.ScopeSentryError) as excinfo:
        sentry.rpc(_config(stub), "tools/list")
    assert "HTTP 500" in str(excinfo.value)
    assert "secret-key" not in str(excinfo.value)


def test_rpc_error_object(stub: _Stub) -> None:
    stub.push({"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "nope"}})
    with pytest.raises(sentry.ScopeSentryError, match="RPC error"):
        sentry.rpc(_config(stub), "missing")


def test_rpc_invalid_body(stub: _Stub) -> None:
    stub.push("not json at all")
    with pytest.raises(sentry.ScopeSentryError, match="invalid JSON-RPC"):
        sentry.rpc(_config(stub), "tools/list")


def test_list_tools_filters_non_mappings(stub: _Stub) -> None:
    stub.push({"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "search_asset"}, "junk"]}})
    assert sentry.list_tools(_config(stub)) == [{"name": "search_asset"}]


def test_call_tool_unwraps_json_content(stub: _Stub) -> None:
    stub.push(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"content": [{"type": "text", "text": '{"assets": [1]}'}]},
        }
    )
    assert sentry.call_tool(_config(stub), "search_asset", {"q": "x"}) == {"assets": [1]}
    assert stub.requests[0]["params"] == {"name": "search_asset", "arguments": {"q": "x"}}


def test_call_tool_raises_on_iserror(stub: _Stub) -> None:
    stub.push(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"isError": True, "content": [{"type": "text", "text": "denied"}]},
        }
    )
    with pytest.raises(sentry.ScopeSentryError, match="search_asset"):
        sentry.call_tool(_config(stub), "search_asset")


def test_asset_entries_maps_record() -> None:
    record = {
        "ip": "10.0.0.5",
        "domain": "App.Example.COM.",
        "url": "https://app.example.com/login",
        "port": "443",
        "protocol": "tcp",
        "service": "https",
        "company": "ACME",
        "secret": "nope",
    }
    entries = sentry.asset_entries(record)
    values = {kind: value for kind, value, _meta in entries}
    assert values["ip"] == "10.0.0.5"
    assert values["subdomain"] == "app.example.com"
    assert values["url"] == "https://app.example.com/login"
    assert values["service"] == "10.0.0.5:443/tcp (https)"
    assert all("secret" not in meta for _kind, _value, meta in entries)
    assert sentry.asset_entries("nope") == []
    assert sentry.asset_entries({"ip": "999.1.1.1"}) == []
    assert "service" not in {kind for kind, _value, _meta in sentry.asset_entries({"ip": "10.0.0.5", "port": 70000})}


def test_import_records_dedupes_and_counts() -> None:
    graph = _Graph()
    records = [
        {"ip": "10.0.0.5"},
        {"ip": "10.0.0.5"},
        {"domain": "blocked.example"},
        {"note": "nothing usable"},
    ]
    summary = sentry.import_records(graph, records)
    assert summary == {"records": 4, "inserted": 1, "existing": 1, "rejected": 2}
    assert len(graph.nodes) == 1


def test_sync_imports_tool_answer(stub: _Stub) -> None:
    answer = {"assets": [{"ip": "10.1.1.2", "port": 88, "service": "kerberos"}]}
    stub.push(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"content": [{"type": "text", "text": json.dumps(answer)}]},
        }
    )
    summary = sentry.sync(_config(stub), _Graph(), tool="search_asset", arguments={"q": "redlab"})
    assert summary["tool"] == "search_asset"
    assert summary["fetched"] == 1
    assert summary["inserted"] == 2
