"""Mutation runner for the loop duplicate-intent contract.

Each mutant attacks one guarantee: only in-flight intents dedupe, the
direction fingerprint must match, legacy target payloads still bind assets,
shared assets or lineage refuse a direction, and identical wording with no
target signal is a duplicate regardless of lineage.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mutation_common import run_all  # noqa: E402

MUTATIONS = {
    "legacy_target_ids_ignored": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Stop reading the legacy target_ids payload key",
        "old": '    if raw_values is None:\n        raw_values = meta.get("target_ids")',
        "new": '    if False:\n        raw_values = meta.get("target_ids")',
        "expected": "test_duplicate_intent_reads_legacy_target_payloads must fail",
    },
    "legacy_target_id_ignored": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Stop reading the legacy scalar target_id payload key",
        "old": '    if raw_values is None:\n        raw_values = meta.get("target_id")',
        "new": '    if False:\n        raw_values = meta.get("target_id")',
        "expected": "test_duplicate_intent_reads_legacy_target_payloads must fail",
    },
    "lineage_gate_restored": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Require empty lineage before accepting an asset-less duplicate",
        "old": "        if not list(assets or ()) and not other_assets:",
        "new": (
            "        if not list(assets or ()) and not other_assets and not list(parents or ()) and not other_parents:"
        ),
        "expected": "test_duplicate_intent_ignores_lineage_when_neither_side_binds_assets must fail",
    },
    "pending_not_in_flight": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Treat queued pending intents as finished",
        "old": 'IN_FLIGHT_STATES = frozenset({"pending", "open", "running", "paused"})',
        "new": 'IN_FLIGHT_STATES = frozenset({"open", "running", "paused"})',
        "expected": "test_duplicate_intent_pending_counts_as_in_flight must fail",
    },
    "fingerprint_check_off": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Dedupe on shared assets alone, ignoring the direction",
        "old": '        if direction_fingerprint(str(getattr(node, "text", ""))) != fingerprint:\n            continue',
        "new": "        if False:\n            continue",
        "expected": "test_duplicate_intent_requires_matching_direction must fail",
    },
    "shared_asset_check_off": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Stop refusing a direction that shares an asset",
        "old": "        if shares_any(assets, other_assets):",
        "new": "        if False:",
        "expected": "test_duplicate_intent_needs_shared_target_or_lineage must fail",
    },
    "lineage_check_off": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Stop refusing a direction that shares lineage",
        "old": "        if shares_any(parents, other_parents):",
        "new": "        if False:",
        "expected": "test_duplicate_intent_needs_shared_target_or_lineage must fail",
    },
    "in_flight_ignored": {
        "file": "modules/loop/duplicate_intent.py",
        "description": "Let finished intents count as duplicates",
        "old": "        if not in_flight(node):\n            continue",
        "new": "        if False:\n            continue",
        "expected": "test_duplicate_intent_needs_shared_target_or_lineage must fail",
    },
}

TEST_TARGETS = ["tests/test_loop_coordination.py"]


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    return run_all(MUTATIONS, TEST_TARGETS)


if __name__ == "__main__":
    sys.exit(main())
