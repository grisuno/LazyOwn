"""Mutation runner for the coverage-mode finish gate.

Each mutant attacks one guarantee: coverage mode gates finish_plan, open
cells refuse it, the preview stays capped and the remainder is reported.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "coverage_gate_ignored": {
        "file": "modules/loop/planner_agent.py",
        "description": "Let finish_plan ignore coverage mode",
        "old": "        if coverage_frontier.enabled(planner.task_id, planner.store):",
        "new": "        if False:",
        "expected": "test_finish_plan_refuses_while_coverage_mode_has_open_cells must fail",
    },
    "open_cells_ignored": {
        "file": "modules/loop/planner_agent.py",
        "description": "Finish even with uncovered frontier cells",
        "old": "            if total:",
        "new": "            if False:",
        "expected": "test_finish_plan_refuses_while_coverage_mode_has_open_cells must fail",
    },
    "preview_uncapped": {
        "file": "modules/loop/planner_agent.py",
        "description": "List every open cell in the refusal",
        "old": "                preview = coverage_frontier.rows(planner.task_id, planner.graph, planner.assets, planner.store, top_n=5)",
        "new": "                preview = coverage_frontier.rows(planner.task_id, planner.graph, planner.assets, planner.store, top_n=50)",
        "expected": "test_finish_plan_refuses_while_coverage_mode_has_open_cells must fail",
    },
    "more_suffix_off": {
        "file": "modules/loop/planner_agent.py",
        "description": "Hide the remaining uncovered cell count",
        "old": '                more = f" (+{total - len(preview)} more)" if total > len(preview) else ""',
        "new": '                more = ""',
        "expected": "test_finish_plan_refuses_while_coverage_mode_has_open_cells must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_coordination.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
