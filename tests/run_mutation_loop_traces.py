"""Mutation runner for the shared worker-trace contract.

Each mutant attacks one guarantee: an intent id is required, details are
capped and their omission reported, ids are deduped, only executed intents
are listed, the list cap holds and hits keep their work attribution.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "intent_required_off": {
        "file": "modules/loop/traces.py",
        "description": "Accept an empty intent id",
        "old": '    if int(intent_id or 0) <= 0:\n        raise ValueError("intent_id is required")',
        "new": '    if False:\n        raise ValueError("intent_id is required")',
        "expected": "test_trace_view_requires_an_intent must fail",
    },
    "detail_cap_off": {
        "file": "modules/loop/traces.py",
        "description": "Fetch every requested step detail",
        "old": "    ids = ids[:MAX_DETAIL_STEPS]",
        "new": "    ids = ids",
        "expected": "test_trace_view_caps_details_and_reports_omitted_ids must fail",
    },
    "omitted_not_reported": {
        "file": "modules/loop/traces.py",
        "description": "Drop the omitted step ids from the notice",
        "old": "    omitted = ids[MAX_DETAIL_STEPS:]",
        "new": "    omitted = []",
        "expected": "test_trace_view_caps_details_and_reports_omitted_ids must fail",
    },
    "duplicates_kept": {
        "file": "modules/loop/traces.py",
        "description": "Keep duplicate step ids",
        "old": "        if value > 0 and value not in ids:",
        "new": "        if value > 0:",
        "expected": "test_trace_view_caps_details_and_reports_omitted_ids must fail",
    },
    "executed_states_all": {
        "file": "modules/loop/traces.py",
        "description": "List unstarted intents as executed works",
        "old": '        if str(getattr(node, "state", "")) not in EXECUTED_STATES:\n            continue',
        "new": "        if False:\n            continue",
        "expected": "test_executed_works_filters_states_keywords_and_cap must fail",
    },
    "list_cap_off": {
        "file": "modules/loop/traces.py",
        "description": "Ignore the executed-works return cap",
        "old": "    cap = max(1, min(MAX_LIST_LIMIT, int(limit or DEFAULT_LIST_LIMIT)))",
        "new": "    cap = 10**6",
        "expected": "test_executed_works_filters_states_keywords_and_cap must fail",
    },
    "hit_attribution_dropped": {
        "file": "modules/loop/traces.py",
        "description": "Drop the intent id from keyword hits",
        "old": '            "intent_id": hit.get("intent_id", 0),',
        "new": '            "intent_id": 0,',
        "expected": "test_compact_hits_keep_attribution_and_bound_output must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_traces.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
