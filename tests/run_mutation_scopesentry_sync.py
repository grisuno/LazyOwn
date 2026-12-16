"""Mutation runner for the native ScopeSentry sync client.

Each mutant attacks one guarantee: only HTTP(S) endpoints, the API key
travels as a header, non-200 answers and MCP ``isError`` results raise,
and asset normalisation stays bounded.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "scheme_unchecked": {
        "file": "modules/scopesentry_sync.py",
        "description": "Reject https endpoints",
        "old": '    if parsed.scheme not in ("http", "https"):',
        "new": '    if parsed.scheme not in ("http",):',
        "expected": "test_validate_url_accepts_http must fail",
    },
    "jsonrpc_version_drifted": {
        "file": "modules/scopesentry_sync.py",
        "description": "Send a non JSON-RPC 2.0 envelope",
        "old": '    body: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "id": request_id, "method": method}',
        "new": '    body: dict[str, Any] = {"jsonrpc": "1.0", "id": request_id, "method": method}',
        "expected": "test_rpc_posts_jsonrpc_with_api_key must fail",
    },
    "api_key_header_dropped": {
        "file": "modules/scopesentry_sync.py",
        "description": "Do not send the API key header",
        "old": '        headers["X-API-Key"] = config.api_key',
        "new": "        pass",
        "expected": "test_rpc_posts_jsonrpc_with_api_key must fail",
    },
    "http_status_unchecked": {
        "file": "modules/scopesentry_sync.py",
        "description": "Accept non-200 HTTP answers",
        "old": "    if response.status_code != 200:",
        "new": "    if False:",
        "expected": "test_rpc_errors_never_leak_the_key must fail",
    },
    "iserror_ignored": {
        "file": "modules/scopesentry_sync.py",
        "description": "Treat an MCP error result as success",
        "old": '    if isinstance(result, Mapping) and result.get("isError"):',
        "new": "    if False:",
        "expected": "test_call_tool_raises_on_iserror must fail",
    },
    "port_unbounded": {
        "file": "modules/scopesentry_sync.py",
        "description": "Accept out-of-range service ports",
        "old": "    if ip and 0 < port < 65536:",
        "new": "    if ip and port:",
        "expected": "test_asset_entries_maps_record must fail",
    },
}

TEST_TARGETS = ["tests/test_scopesentry_sync.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
