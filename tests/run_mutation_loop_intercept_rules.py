"""Mutation runner for the intercept always-allow denylist.

Each mutant attacks one guarantee: denylisted programs are refused for
argv allow rules, and the program-name normalisation cannot be bypassed
with extensions, versions or mkfs variants.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "denylist_off": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Never deny an always-allow program",
        "old": "    return program_name(program) in ALWAYS_ALLOW_DENYLIST",
        "new": "    return False",
        "expected": "test_always_allow_denylist_normalizes_program_names must fail",
    },
    "extension_unstripped": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Keep launcher extensions when normalising",
        "old": "        if name.endswith(extension):",
        "new": "        if False:",
        "expected": "test_always_allow_denylist_normalizes_program_names must fail",
    },
    "version_unstripped": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Keep trailing version digits when normalising",
        "old": '    while end and (name[end - 1] == "." or name[end - 1].isdigit()):',
        "new": '    while False and (name[end - 1] == "." or name[end - 1].isdigit()):',
        "expected": "test_always_allow_denylist_normalizes_program_names must fail",
    },
    "mkfs_fold_off": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Do not fold mkfs variants",
        "old": '    if name.startswith("mkfs."):\n        return "mkfs"',
        "new": '    if False:\n        return "mkfs"',
        "expected": "test_always_allow_denylist_normalizes_program_names must fail",
    },
    "guard_denylist_skipped": {
        "file": "modules/loop/guard.py",
        "description": "Store an always-allow rule for a denylisted program",
        "old": '        if action == "allow" and kind == "argv_prefix":',
        "new": "        if False:",
        "expected": "test_guard_refuses_to_always_allow_a_denylisted_program must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_intercept_rules.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
