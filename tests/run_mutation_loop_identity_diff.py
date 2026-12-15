"""Mutation runner for the loop identity-diff contract.

Each mutant attacks one guarantee: credential headers stay classified and
hidden, JSON bodies compare structurally, field names stay bounded and
shortened, size/length caps stop comparisons, encodings decode, request
equality includes the URL and binary bodies keep their raw length.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "credential_cookie_ignored": {
        "file": "modules/loop/identity_diff.py",
        "description": "Stop treating the Cookie header as a credential",
        "old": 'CREDENTIAL_HEADERS = frozenset({"authorization", "cookie", "x-api-key"})',
        "new": 'CREDENTIAL_HEADERS = frozenset({"authorization", "x-api-key"})',
        "expected": "test_same_request_with_different_session_reports_credential_change must fail",
    },
    "json_equality_off": {
        "file": "modules/loop/identity_diff.py",
        "description": "Compare JSON bodies as raw text",
        "old": "        return parsed_left == parsed_right",
        "new": "        return left == right",
        "expected": "test_json_body_equality_ignores_whitespace_and_key_order must fail",
    },
    "changed_fields_unbounded": {
        "file": "modules/loop/identity_diff.py",
        "description": "Never flag truncated changed-field lists",
        "old": "    return rendered, len(names) > MAX_CHANGED_FIELDS or shortened",
        "new": "    return rendered, False",
        "expected": "test_changed_json_fields_are_names_only_and_bounded must fail",
    },
    "field_name_shortening_off": {
        "file": "modules/loop/identity_diff.py",
        "description": "Emit unbounded changed-field names",
        "old": '            rendered.append(name[: MAX_FIELD_NAME_CHARS - 3] + "...")',
        "new": "            rendered.append(name)",
        "expected": "test_long_changed_field_names_are_shortened_and_flagged must fail",
    },
    "size_cap_removed": {
        "file": "modules/loop/identity_diff.py",
        "description": "Raise the body cap so oversized bodies compare",
        "old": "MAX_BODY_BYTES = 1_048_576",
        "new": "MAX_BODY_BYTES = 10**9",
        "expected": "test_oversized_body_is_a_limitation_not_a_partial_compare must fail",
    },
    "gzip_decode_off": {
        "file": "modules/loop/identity_diff.py",
        "description": "Skip gzip decoding before comparison",
        "old": '        if encoding in ("gzip", "x-gzip"):',
        "new": '        if False and encoding in ("gzip", "x-gzip"):',
        "expected": "test_gzip_response_is_decoded_before_comparison must fail",
    },
    "request_match_ignores_url": {
        "file": "modules/loop/identity_diff.py",
        "description": "Declare the request equal even when the URL differs",
        "old": "            and url_a == url_b",
        "new": "            and True",
        "expected": "test_different_url_is_not_the_same_request must fail",
    },
    "credential_values_leaked": {
        "file": "modules/loop/identity_diff.py",
        "description": "Include the credential headers in the returned state",
        "old": '    return "same" if baseline == comparison else "different"',
        "new": '    return "same" if baseline == comparison else f"different:{baseline}"',
        "expected": "test_same_request_with_different_session_reports_credential_change must fail",
    },
    "binary_body_mangled": {
        "file": "modules/loop/identity_diff.py",
        "description": "Route binary bodies through text replacement before measuring",
        "old": '    data = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8", "replace")',
        "new": '    data = str(raw).encode("utf-8", "replace")',
        "expected": "test_binary_request_body_is_measured_before_text_decoding must fail",
    },
    "content_length_ignored": {
        "file": "modules/loop/identity_diff.py",
        "description": "Compare bodies even when the declared length disagrees",
        "old": "        if declared_length != len(data):",
        "new": "        if False:",
        "expected": "test_declared_content_length_mismatch_is_a_limitation must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_identity_diff.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
