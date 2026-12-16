"""Mutation runner for the Bedrock gateway helpers.

Each mutant attacks one guarantee: reserved headers stay rejected,
duplicates collapse, plain HTTP is loopback-only, the token is printable,
the Bedrock body drops streaming, and truncated eventstream frames are
never yielded.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "reserved_allowed": {
        "file": "modules/bedrock_gateway.py",
        "description": "Allow reserved headers as custom headers",
        "old": "        if name.lower() in RESERVED_HEADERS:",
        "new": "        if False:",
        "expected": "test_parse_headers_rejects must fail",
    },
    "duplicates_collapse": {
        "file": "modules/bedrock_gateway.py",
        "description": "Accept duplicate custom headers",
        "old": "        if canonical in headers:",
        "new": "        if False:",
        "expected": "test_parse_headers_rejects must fail",
    },
    "remote_http_allowed": {
        "file": "modules/bedrock_gateway.py",
        "description": "Allow plain HTTP to a remote gateway",
        "old": '        or (parsed.scheme == "http" and not loopback)',
        "new": "        or False",
        "expected": "test_validate_gateway_rejects must fail",
    },
    "token_printability_unchecked": {
        "file": "modules/bedrock_gateway.py",
        "description": "Accept control characters in the bearer token",
        "old": "    if not valid_header_value(token):",
        "new": "    if not token:",
        "expected": "test_validate_gateway_rejects must fail",
    },
    "stream_kept_in_body": {
        "file": "modules/bedrock_gateway.py",
        "description": "Keep the stream flag in the Bedrock body",
        "old": '    body = {key: value for key, value in dict(messages_body).items() if key not in ("stream", "model")}',
        "new": '    body = {key: value for key, value in dict(messages_body).items() if key not in ("model",)}',
        "expected": "test_invoke_body_adapts_messages_request must fail",
    },
    "truncated_frame_yielded": {
        "file": "modules/bedrock_gateway.py",
        "description": "Yield payloads from truncated eventstream frames",
        "old": "        if total_len < EVENTSTREAM_PRELUDE_LEN + EVENTSTREAM_TRAILER_LEN or offset + total_len > total:",
        "new": "        if total_len < EVENTSTREAM_PRELUDE_LEN + EVENTSTREAM_TRAILER_LEN:",
        "expected": "test_iter_eventstream_stops_on_truncated_frame must fail",
    },
}

TEST_TARGETS = ["tests/test_bedrock_gateway.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
