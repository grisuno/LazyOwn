"""Mutation runner for the retest verdict taxonomy and negative control.

Each mutant attacks one guarantee: a positive verdict only stands when a
stored benign baseline does not show the same anomaly, a blocked control
never counts as proof, and the control state is recorded on the finding.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "control_ignored": {
        "file": "modules/loop/retester.py",
        "description": "Skip the negative control for positive verdicts",
        "old": '        if verdict in ("reproduced", "fixed"):\n            negative_control, control_evidence = self._negative_control(',
        "new": "        if False:\n            negative_control, control_evidence = self._negative_control(",
        "expected": "test_negative_control_passed_is_recorded must fail",
    },
    "control_never_fails": {
        "file": "modules/loop/retester.py",
        "description": "Accept a control that shows the same anomaly markers",
        "old": "        if shared:",
        "new": "        if False:",
        "expected": "test_negative_control_failed_downgrades must fail",
    },
    "control_state_dropped": {
        "file": "modules/loop/retester.py",
        "description": "Do not record the control state on the retest",
        "old": '            "negative_control": negative_control,\n',
        "new": "",
        "expected": "test_negative_control_passed_is_recorded must fail",
    },
    "control_blocked_ignored": {
        "file": "modules/loop/retester.py",
        "description": "Keep a positive verdict when the control was blocked",
        "old": '            if negative_control in ("failed", "blocked"):',
        "new": '            if negative_control == "failed":',
        "expected": "test_negative_control_blocked_by_gate_downgrades must fail",
    },
    "control_marks_generic": {
        "file": "modules/loop/retester.py",
        "description": "Match the generic 200 marker between exploit and control",
        "old": '_CONTROL_MARKS = tuple(mark for mark in _SUCCESS_MARKS if mark != "200")',
        "new": "_CONTROL_MARKS = _SUCCESS_MARKS",
        "expected": "test_negative_control_passed_is_recorded must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_idempotent_retest.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
