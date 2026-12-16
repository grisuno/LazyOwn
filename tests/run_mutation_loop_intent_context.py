"""Mutation runner for the intent context tool.

Each mutant attacks one guarantee: only linked evidence is returned,
paging advances with the cursor, meta summaries stay allowlisted, and the
worker prompt hands the references to its intent.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "kinds_narrowed": {
        "file": "modules/loop/intent_context.py",
        "description": "Ignore proven evidence edges",
        "old": 'REFERENCE_KINDS = ("yields", "proves")',
        "new": 'REFERENCE_KINDS = ("yields",)',
        "expected": "test_references_bind_only_linked_evidence must fail",
    },
    "before_ignored": {
        "file": "modules/loop/intent_context.py",
        "description": "Page from the start whatever the cursor",
        "old": "    if int(before or 0) > 0:",
        "new": "    if False:",
        "expected": "test_references_page_with_before_cursor must fail",
    },
    "kind_check_off": {
        "file": "modules/loop/intent_context.py",
        "description": "Accept any node as an intent",
        "old": '    if node is None or node.kind != "intent":',
        "new": "    if node is None:",
        "expected": "test_references_reject_non_intent must fail",
    },
    "meta_unfiltered": {
        "file": "modules/loop/intent_context.py",
        "description": "Leak every meta key into the summary",
        "old": '"meta": {key: meta[key] for key in _META_KEYS if meta.get(key) not in (None, "")},',
        "new": '"meta": dict(meta),',
        "expected": "test_references_bind_only_linked_evidence must fail",
    },
    "next_before_dropped": {
        "file": "modules/loop/intent_context.py",
        "description": "Offer no cursor for the next page",
        "old": '        out["next_before"] = window[-1]',
        "new": "        pass",
        "expected": "test_references_page_with_before_cursor must fail",
    },
    "worker_prompt_dropped": {
        "file": "modules/loop/worker_agentic.py",
        "description": "Keep linked evidence out of the worker prompt",
        "old": '        dynamic = [f"Intent #{intent.node_id}: {intent.text[:300]}{intent_refs}", os_line, skills_block]',
        "new": '        dynamic = [f"Intent #{intent.node_id}: {intent.text[:300]}", os_line, skills_block]',
        "expected": "test_worker_prompt_hands_linked_evidence_to_intent must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_intent_context.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
