"""Mutation runner for the execution guards (facts, shadow, turbo).

Each mutant attacks one guarantee: write-tool calls reset the detectors,
shadow mode comes from config, shadow and turbo never settle the worker,
and a trip is persisted as a fact.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "write_set_ignored": {
        "file": "modules/loop/execution_guards.py",
        "description": "Treat every tool call as a poll",
        "old": '        if str(tool or "") not in POLL_RESET_TOOLS:',
        "new": "        if True:",
        "expected": "test_write_tool_call_resets_the_detectors must fail",
    },
    "write_no_reset": {
        "file": "modules/loop/execution_guards.py",
        "description": "Skip the detector reset after a write tool",
        "old": "        self.reset()\n        return True",
        "new": "        return True",
        "expected": "test_write_tool_call_resets_the_detectors must fail",
    },
    "shadow_cfg_ignored": {
        "file": "modules/loop/execution_guards.py",
        "description": "Ignore the configured shadow mode",
        "old": '            shadow=bool(cfg.get("shadow", False)),',
        "new": "            shadow=False,",
        "expected": "test_execution_guards_shadow_from_config must fail",
    },
    "worker_shadow_bypassed": {
        "file": "modules/loop/worker_core.py",
        "description": "Always settle on a guard trip",
        "old": "        if guards.shadow or self._turbo_enabled():",
        "new": "        if False:",
        "expected": "test_worker_guard_trip_records_fact_and_shadow_mode must fail",
    },
    "worker_turbo_bypassed": {
        "file": "modules/loop/worker_core.py",
        "description": "Ignore turbo mode on a guard trip",
        "old": "        if guards.shadow or self._turbo_enabled():",
        "new": "        if guards.shadow:",
        "expected": "test_worker_guard_trip_records_fact_and_shadow_mode must fail",
    },
    "guard_fact_dropped": {
        "file": "modules/loop/worker_core.py",
        "description": "Do not persist the guard trip as a fact",
        "old": "        self._record_guard_fact(intent, event, command)",
        "new": "        pass",
        "expected": "test_worker_guard_trip_records_fact_and_shadow_mode must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_execution_guards.py", "tests/test_lazy_agent.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
