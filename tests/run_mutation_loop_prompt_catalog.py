"""Mutation runner for the prompt catalog fallback.

Each mutant attacks one guarantee: out-of-catalog variables drop the
override, runtime values extend the catalog, and a blank override falls
back to the code default.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "unknown_var_accepted": {
        "file": "modules/loop/harness_prompts.py",
        "description": "Render an override with out-of-catalog variables",
        "old": "    if text and unknown_variables(agent, text, values):",
        "new": "    if False:",
        "expected": "test_override_with_unknown_variable_falls_back_to_default must fail",
    },
    "runtime_value_not_catalogued": {
        "file": "modules/loop/harness_prompts.py",
        "description": "Ignore runtime template values when validating",
        "old": "    catalogue = set(values or {}) | template_variables(render_default(agent))",
        "new": "    catalogue = template_variables(render_default(agent))",
        "expected": "test_override_with_unknown_variable_falls_back_to_default must fail",
    },
    "blank_override_no_default": {
        "file": "modules/loop/harness_prompts.py",
        "description": "Return an empty body for a blank override",
        "old": '    body = text or str(render_default(agent, values) or "").strip()',
        "new": "    body = text",
        "expected": "test_override_wins_and_blank_falls_back must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_harness_prompts.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
