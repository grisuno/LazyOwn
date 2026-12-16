"""Mutation runner for the loop lease wait contract.

Each mutant attacks one guarantee: a free lease is claimed, a held lease is
actually waited on, a timeout reports the lease as still held, and the wait
bound is capped at the documented maximum.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "wait_never_claims": {
        "file": "modules/loop/leases.py",
        "description": "Report a free lease without claiming it",
        "old": "                lease = self.try_claim(task_id, node_id, worker, ttl_sec=ttl_sec)",
        "new": "                lease = None",
        "expected": "test_wait_free_claims_immediately_when_free must fail",
    },
    "wait_ignores_held_lease": {
        "file": "modules/loop/leases.py",
        "description": "Return immediately even while another holder owns the lease",
        "old": "            if not self.active(task_id, node_id):",
        "new": "            if True:",
        "expected": "test_wait_free_times_out_on_held_lease must fail",
    },
    "wait_timeout_reports_free": {
        "file": "modules/loop/leases.py",
        "description": "Report a timed-out wait as free",
        "old": '                    "free": False,\n                    "claimed": False,',
        "new": '                    "free": True,\n                    "claimed": False,',
        "expected": "test_wait_free_times_out_on_held_lease must fail",
    },
    "wait_cap_removed": {
        "file": "modules/loop/leases.py",
        "description": "Honor an uncapped caller wait bound",
        "old": "        limit = min(max(float(max_wait_s), 0.0), MAX_LEASE_WAIT_SEC)",
        "new": "        limit = max(float(max_wait_s), 0.0)",
        "expected": "test_wait_free_applies_the_wait_cap must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_leases.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
