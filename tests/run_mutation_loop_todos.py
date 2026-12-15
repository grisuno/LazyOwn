"""Mutation runner for the planner todo prompt contract.

Each mutant attacks one guarantee: todo states render as distinct marks,
the advance guidance rides along, an empty list stays explicit and the
render limit is honored.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "marks_off": {
        "file": "modules/loop/planner_agent.py",
        "description": "Render every todo with the pending mark",
        "old": 'TODO_MARKS = {"pending": "☐", "in_progress": "▶", "done": "✔"}',
        "new": "TODO_MARKS = {}",
        "expected": "test_planner_todo_block_uses_status_marks_and_guidance must fail",
    },
    "in_progress_mark_wrong": {
        "file": "modules/loop/planner_agent.py",
        "description": "Render in-progress steps as pending",
        "old": '"in_progress": "▶"',
        "new": '"in_progress": "☐"',
        "expected": "test_planner_todo_block_uses_status_marks_and_guidance must fail",
    },
    "guidance_dropped": {
        "file": "modules/loop/planner_agent.py",
        "description": "Drop the advance guidance from the todo block",
        "old": '    return "\\n".join(lines) + "\\n" + TODO_ADVANCE_GUIDANCE',
        "new": '    return "\\n".join(lines)',
        "expected": "test_planner_todo_block_uses_status_marks_and_guidance must fail",
    },
    "empty_not_handled": {
        "file": "modules/loop/planner_agent.py",
        "description": "Return guidance for an empty todo list",
        "old": '    if not lines:\n        return "(empty)"',
        "new": '    if False:\n        return "(empty)"',
        "expected": "test_planner_todo_block_uses_status_marks_and_guidance must fail",
    },
    "limit_ignored": {
        "file": "modules/loop/planner_agent.py",
        "description": "Render every todo regardless of the prompt limit",
        "old": "        for item in (items or [])[:limit]",
        "new": "        for item in items or []",
        "expected": "test_planner_todo_block_uses_status_marks_and_guidance must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_harness.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
