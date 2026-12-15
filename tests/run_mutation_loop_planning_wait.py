"""Mutation runner for planning-wait validation.

Each mutant attacks one guarantee: duplicate prerequisites are refused,
ready intents need a future schedule, due intents are refused, blocked
intents need a reason, blocked facts need a revisit condition, and the
planner records the next check time.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "duplicate_check_off": {
        "file": "modules/loop/planning_wait.py",
        "description": "Accept repeated prerequisite ids",
        "old": "        if node_id in seen:",
        "new": "        if False:",
        "expected": "test_duplicate_and_blocked_without_reason_are_refused must fail",
    },
    "ready_schedule_ignored": {
        "file": "modules/loop/planning_wait.py",
        "description": "Treat a ready intent as waiting work",
        "old": "                if when is None:",
        "new": "                if False:",
        "expected": "test_ready_intent_needs_a_future_schedule must fail",
    },
    "due_schedule_ignored": {
        "file": "modules/loop/planning_wait.py",
        "description": "Accept an already-due schedule",
        "old": "                elif when <= current:",
        "new": "                elif False:",
        "expected": "test_ready_intent_needs_a_future_schedule must fail",
    },
    "blocked_reason_ignored": {
        "file": "modules/loop/planning_wait.py",
        "description": "Accept a blocked intent without a reason",
        "old": "                if not _blocker_reason(node):",
        "new": "                if False:",
        "expected": "test_duplicate_and_blocked_without_reason_are_refused must fail",
    },
    "fact_revisit_ignored": {
        "file": "modules/loop/planning_wait.py",
        "description": "Accept a blocked fact without a revisit condition",
        "old": '            elif not str(meta.get("revisit_condition") or meta.get("revisit") or "").strip():',
        "new": "            elif False:",
        "expected": "test_done_intent_and_unproven_fact_are_refused must fail",
    },
    "next_check_dropped": {
        "file": "modules/loop/planner_agent.py",
        "description": "Hide the next check time from the wait hint",
        "old": "        if wake:",
        "new": "        if False:",
        "expected": "test_lazyown_planning_wait_requires_existing_prerequisites must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_planning_wait.py", "tests/test_loop_harness.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
