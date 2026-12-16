"""Mutation runner for hierarchical loop budgets.

Each mutant attacks one guarantee: the wrap-up reserve stays spendable
only by the wrap-up, the planner estimate is counted before a round, and
the engine forces the wrap-up when no planner+worker cycle fits.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "reserve_ignored": {
        "file": "modules/loop/tokens.py",
        "description": "Count the wrap-up reserve as spendable",
        "old": "    return max(0, limit - policy.wrapup_reserve(limit) - used)",
        "new": "    return max(0, limit - used)",
        "expected": "test_planner_affordable_needs_cycle_room must fail",
    },
    "planner_floor_off": {
        "file": "modules/loop/tokens.py",
        "description": "Drop the planner estimate floor",
        "old": "    return max(1_000, estimate_worker_tokens(ledger, task_id) // 4)",
        "new": "    return estimate_worker_tokens(ledger, task_id) // 4",
        "expected": "test_planner_estimate_has_floor must fail",
    },
    "planner_estimate_halved": {
        "file": "modules/loop/tokens.py",
        "description": "Under-estimate the planner round",
        "old": "    return max(1_000, estimate_worker_tokens(ledger, task_id) // 4)",
        "new": "    return max(1_000, estimate_worker_tokens(ledger, task_id) // 2)",
        "expected": "test_planner_affordable_counts_planner_estimate must fail",
    },
    "gate_never_wraps": {
        "file": "modules/loop/engine_core.py",
        "description": "Start a round the budget cannot pay for",
        "old": '            if verdict.get("action") == "wrapup":',
        "new": "            if False:",
        "expected": "test_pre_round_gate_forces_wrapup_when_cycle_unaffordable must fail",
    },
    "gate_swallows_verdict": {
        "file": "modules/loop/engine_core.py",
        "description": "Report a clean gate after forcing the wrap-up",
        "old": '                return "token_budget"',
        "new": '                return ""',
        "expected": "test_pre_round_gate_forces_wrapup_when_cycle_unaffordable must fail",
    },
    "prompt_budget_line_off": {
        "file": "modules/lazy_loop.py",
        "description": "Hide the remaining budget from the model",
        "old": "        if token_limit:",
        "new": "        if False:",
        "expected": "test_build_prompt_context_carries_budget_line must fail",
    },
}

TEST_TARGETS = [
    "tests/test_loop_tokens.py",
    "tests/test_lazy_agent.py::test_pre_round_gate_forces_wrapup_when_cycle_unaffordable",
    "tests/test_lazy_loop.py::test_build_prompt_context_carries_budget_line",
]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
