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
    "construction_denylist_skipped": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Allow constructing argv allow rules for code runners",
        "old": '    if verdict == "allow" and kind == "argv_prefix":\n        return check_argv_allow(argv_prefix(pattern))',
        "new": '    if False:\n        return check_argv_allow(argv_prefix(pattern))',
        "expected": "test_rule_construction_refuses_argv_allow_for_code_runners must fail",
    },
    "human_only_off": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Never mark an ask shadowing a deny as human-only",
        "old": "        if rule.matches(command):\n            return True",
        "new": "        if False:\n            return True",
        "expected": "test_human_only_ask_shadowing_deny must fail",
    },
    "may_match_off": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Ignore a deny that may match a compound command",
        "old": '        if rule.kind == "argv_prefix" and argv_prefix_may_match(command, rule.pattern):',
        "new": "        if False:",
        "expected": "test_human_only_deny_may_match_compound_command must fail",
    },
    "guard_flag_dropped": {
        "file": "modules/loop/guard.py",
        "description": "Do not expose human_only on the guard decision",
        "old": "                decision[\"human_only\"] = resolution.human_only",
        "new": "                pass",
        "expected": "test_guard_marks_human_only_ask must fail",
    },
    "e00642f_fast_path_ignores_human_only": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Let turbo/auto approve a shadowed ask again",
        "old": "    if verdict != \"ask\" or human_only:\n        return verdict",
        "new": "    if verdict != \"ask\":\n        return verdict",
        "expected": "test_e00642f_shadowed_ask_is_never_turbo_approved must fail",
    },
    "guard_error_auto_approvable": {
        "file": "modules/loop/intercept_rules.py",
        "description": "Let a guard evaluation failure be auto-approved",
        "old": '            source="guard_error",\n            human_only=True,',
        "new": '            source="guard_error",\n            human_only=False,',
        "expected": "test_guard_error_is_human_only_even_with_every_fast_path must fail",
    },
    "worker_pipeline_human_only_off": {
        "file": "modules/loop/command_pipeline.py",
        "description": "Ignore hidden deny on an ask in the shared pipeline",
        "old": '            human_only = bool(decision.get("human_only"))',
        "new": "            human_only = False",
        "expected": "test_command_pipeline_holds_human_only_even_with_auto_approve must fail",
    },
    "catalogue_fallback_off": {
        "file": "modules/loop/harness_prompts.py",
        "description": "Leak a lane override with a missing template variable",
        "old": '    if text and unknown_variables(agent, text, values):\n        text = ""',
        "new": '    if False:\n        text = ""',
        "expected": "test_catalogue_override_never_leaks_literal_or_missing_runtime must fail",
    },
    "actor_dropped": {
        "file": "modules/loop/stores.py",
        "description": "Do not record who decided a pending row",
        "old": '                    item["decided_by"] = str(decided_by or "operator")',
        "new": "                    pass",
        "expected": "test_turbo_approves_pending_live must fail",
    },
    "turbo_poll_off": {
        "file": "modules/loop/stores.py",
        "description": "Never accept a pending row while turbo is switched on",
        "old": "            if turbo is not None and turbo():",
        "new": "            if False:",
        "expected": "test_turbo_approves_pending_live must fail",
    },
}

TEST_TARGETS = [
    "tests/test_loop_intercept_rules.py",
    "tests/test_loop_hardening_quickwins.py",
    "tests/test_loop_policy_resolution.py",
    "tests/test_loop_harness_prompts.py",
]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
