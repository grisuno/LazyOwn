"""Mutation runner for the untrusted prompt envelope.

Each mutant attacks one guarantee: the target-facing block is appended
once, the planner data rule is appended once, the planner system prompt
carries it, and the worker system prompt carries the content rules.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "content_dedup_off": {
        "file": "modules/loop/boundary.py",
        "description": "Append the content rules even when already present",
        "old": '    if CONTENT_RULES in str(body or ""):',
        "new": "    if False:",
        "expected": "test_content_rules_tail_appends_once must fail",
    },
    "data_dedup_off": {
        "file": "modules/loop/boundary.py",
        "description": "Append the data rule even when already present",
        "old": '    if DATA_RULES.strip() in str(body or ""):',
        "new": "    if False:",
        "expected": "test_data_rules_tail_appends_once and test_planner_system_prompt_carries_data_rule_once must fail",
    },
    "planner_data_rule_dropped": {
        "file": "modules/loop/planner_core.py",
        "description": "Omit the data rule from the planner system prompt",
        "old": '        return body + data_rules_tail(body) + artifact_tail(str(_host()._store_path(f"work/{self.task_id}")))',
        "new": '        return body + artifact_tail(str(_host()._store_path(f"work/{self.task_id}")))',
        "expected": "test_planner_system_prompt_carries_data_rule_once must fail",
    },
    "worker_content_rule_dropped": {
        "file": "modules/loop/worker_agentic.py",
        "description": "Omit the content rules from the worker system prompt",
        "old": '            "Finish with a concise factual summary.",\n            CONTENT_RULES,',
        "new": '            "Finish with a concise factual summary.",',
        "expected": "test_worker_system_prompt_carries_untrusted_content_rules must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_boundary.py", "tests/test_loop_coordination.py", "tests/test_lazy_agent.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
