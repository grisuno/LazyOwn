"""Mutation runner for the task reaper.

Each mutant attacks one guarantee: the owner pid is consulted, a live
owner is never harvested, permission errors count as alive, unexpected
probe failures count as dead, and invalid pids fall back to the
heartbeat window.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "owner_pid_ignored": {
        "file": "modules/lazy_reaper.py",
        "description": "Ignore the recorded owner pid",
        "old": "        if owner_pid:",
        "new": "        if False:",
        "expected": "test_dead_owner_pid_expires_despite_fresh_beat must fail",
    },
    "live_owner_harvested": {
        "file": "modules/lazy_reaper.py",
        "description": "Harvest rows whose owner is still alive",
        "old": "            if _pid_alive(owner_pid):",
        "new": "            if False:",
        "expected": "test_live_owner_pid_keeps_stale_row must fail",
    },
    "permission_counts_dead": {
        "file": "modules/lazy_reaper.py",
        "description": "Treat an unsignalable (existing) pid as dead",
        "old": "    except PermissionError:\n        return True",
        "new": "    except PermissionError:\n        return False",
        "expected": "test_permission_error_counts_as_alive must fail",
    },
    "oserror_counts_alive": {
        "file": "modules/lazy_reaper.py",
        "description": "Treat an unexpected probe failure as alive",
        "old": "    except OSError:\n        return False",
        "new": "    except OSError:\n        return True",
        "expected": "test_unexpected_oserror_counts_as_dead must fail",
    },
    "invalid_pid_kept": {
        "file": "modules/lazy_reaper.py",
        "description": "Keep negative owner pids as probe-able values",
        "old": "    return pid if pid > 0 else 0",
        "new": "    return pid",
        "expected": "test_negative_owner_pid_falls_back_to_heartbeat must fail",
    },
}

TEST_TARGETS = ["tests/test_lazy_reaper.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
