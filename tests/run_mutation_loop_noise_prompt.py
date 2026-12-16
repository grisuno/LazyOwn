"""Mutation runner for the loop noise-profile prompt contract.

Each mutant attacks one guarantee: scanner timing/retries follow the rate,
the sqlmap delay is derived, and the per-tool rate flags stay rendered.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "timing_always_t3": {
        "file": "modules/loop/noise_governor.py",
        "description": "Ignore the rate when choosing nmap timing",
        "old": '    timing = "-T2" if rps_int <= 2 else "-T3" if rps_int <= 5 else "-T4"',
        "new": '    timing = "-T3"',
        "expected": "test_render_profile_emits_per_tool_rate_flags must fail",
    },
    "retries_never_one": {
        "file": "modules/loop/noise_governor.py",
        "description": "Keep two retries even in the aggressive profile",
        "old": '    retries = "1" if rps_int > 5 else "2"',
        "new": '    retries = "2"',
        "expected": "test_render_profile_aggressive_uses_t4_and_one_retry must fail",
    },
    "sqlmap_delay_constant": {
        "file": "modules/loop/noise_governor.py",
        "description": "Emit a fixed sqlmap delay instead of one derived from the rate",
        "old": '    delay_sec = f"{1 / rps_int:g}"',
        "new": '    delay_sec = "1"',
        "expected": "test_render_profile_emits_per_tool_rate_flags must fail",
    },
    "nuclei_rate_dropped": {
        "file": "modules/loop/noise_governor.py",
        "description": "Drop nuclei's rate limit from the guidance",
        "old": '            f"- nuclei: -rate-limit {rps_int} -c {concurrency}",',
        "new": '            f"- nuclei: -c {concurrency}",',
        "expected": "test_render_profile_emits_per_tool_rate_flags must fail",
    },
    "nmap_max_rate_dropped": {
        "file": "modules/loop/noise_governor.py",
        "description": "Drop nmap's packet cap from the guidance",
        "old": '            f"- nmap: {timing} --max-rate {rps_int} --max-retries {retries}",',
        "new": '            f"- nmap: {timing} --max-retries {retries}",',
        "expected": "test_render_profile_emits_per_tool_rate_flags must fail",
    },
    "delay_ms_wrong": {
        "file": "modules/loop/noise_governor.py",
        "description": "Report a fixed inter-request delay",
        "old": "    delay_ms = int(1000 / rps_int)",
        "new": "    delay_ms = 1000",
        "expected": "test_render_profile_emits_per_tool_rate_flags must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_noise_governor.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
