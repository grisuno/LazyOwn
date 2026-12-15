"""Mutation runner for provider session affinity.

Each mutant attacks one guarantee: the configured mode decides the
headers, forbidden header names are refused, rotated ids stay bounded and
stable, and pool calls run inside the task-lane scope.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "mode_ignored": {
        "file": "modules/session_affinity.py",
        "description": "Send no header whatever the configured mode",
        "old": '    if mode != "off":',
        "new": "    if False:",
        "expected": "test_auto_header_uses_default_name must fail",
    },
    "forbidden_allowed": {
        "file": "modules/session_affinity.py",
        "description": "Let affinity replace an auth header",
        "old": "    if header.lower() in FORBIDDEN_HEADERS:",
        "new": "    if False:",
        "expected": "test_validate_header_rejects_forbidden_and_invalid must fail",
    },
    "cache_mode_off": {
        "file": "modules/session_affinity.py",
        "description": "Never send the prompt cache key",
        "old": '    cache_key = _ROUTER.session_id(key) if cache_mode == "session" else ""',
        "new": '    cache_key = ""',
        "expected": "test_prompt_cache_key_session_mode must fail",
    },
    "ttl_ignored": {
        "file": "modules/session_affinity.py",
        "description": "Keep expired bindings alive",
        "old": "            if bound is not None and now < bound[1]:",
        "new": "            if bound is not None:",
        "expected": "test_router_is_stable_bounded_and_rotatable must fail",
    },
    "eviction_off": {
        "file": "modules/session_affinity.py",
        "description": "Grow the binding map without bound",
        "old": "            while len(self._routes) >= self.max_bindings:",
        "new": "            while False:",
        "expected": "test_router_is_stable_bounded_and_rotatable must fail",
    },
    "rotate_rebinds": {
        "file": "modules/session_affinity.py",
        "description": "Rotate again even when a newer binding exists",
        "old": "            if bound is not None and bound[0] != previous and now < bound[1]:",
        "new": "            if False:",
        "expected": "test_router_is_stable_bounded_and_rotatable must fail",
    },
    "preview_error_swallowed": {
        "file": "modules/session_affinity.py",
        "description": "Hide a rejected header from the preview",
        "old": "        except ValueError as exc:\n            error = str(exc)",
        "new": '        except ValueError:\n            error = ""',
        "expected": "test_preview_reports_policy_and_header_error must fail",
    },
    "preview_header_unvalidated": {
        "file": "modules/session_affinity.py",
        "description": "Preview a forbidden header as effective",
        "old": "            header = validate_header(candidate)",
        "new": "            header = candidate",
        "expected": "test_preview_reports_policy_and_header_error must fail",
    },
    "pool_scope_dropped": {
        "file": "modules/loop/llm_pool.py",
        "description": "Call members outside the affinity scope",
        "old": "                        affinity_scope(affinity_key),\n",
        "new": "",
        "expected": "test_llm_pool_scopes_member_calls must fail",
    },
}

TEST_TARGETS = ["tests/test_session_affinity.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
