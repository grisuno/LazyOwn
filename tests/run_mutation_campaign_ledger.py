"""Mutation runner for the campaign ledger and spine contract.

Each mutant removes one surface guarantee: durable dedupe, offset reset
after truncation, source redaction, the per-source batch cap, world-frame
extraction or malformed-line accounting. The scoped suite must fail.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MUTATIONS = {
    "dedupe_disabled": {
        "file": "modules/campaign_store.py",
        "description": "Replace duplicate events instead of ignoring them",
        "old": "INSERT OR IGNORE INTO campaign_events",
        "new": "INSERT OR REPLACE INTO campaign_events",
        "expected": "test_insert_events_is_idempotent must fail",
    },
    "truncation_reset_disabled": {
        "file": "modules/campaign_ledger.py",
        "description": "Keep the old offset when the file shrank",
        "old": "start = int(stored.size) if stored is not None and available >= int(stored.size) else 0",
        "new": "start = int(stored.size) if stored is not None else 0",
        "expected": "test_truncation_resets_offset_and_keeps_dedupe must fail",
    },
    "redaction_disabled": {
        "file": "modules/campaign_ledger.py",
        "description": "Persist the raw command line without redaction",
        "old": "    try:\n        return _clean(redact(text), limit)\n    except Exception:\n        return text",
        "new": "    return text",
        "expected": "test_sync_normalizes_every_family must fail",
    },
    "batch_cap_disabled": {
        "file": "modules/campaign_ledger.py",
        "description": "Ignore the per-source event cap",
        "old": "                if len(result.events) >= self._max_events:\n                    break",
        "new": "                if False:\n                    break",
        "expected": "test_max_events_stops_mid_file_and_resumes must fail",
    },
    "world_frames_disabled": {
        "file": "modules/campaign_ledger.py",
        "description": "Do not project world-diff rows into frames",
        "old": "                if source.family == \"world_diff\":\n                    result.frames.append(_world_frame(row))",
        "new": "                if False:\n                    result.frames.append(_world_frame(row))",
        "expected": "test_sync_normalizes_every_family must fail",
    },
    "bad_line_not_counted": {
        "file": "modules/campaign_ledger.py",
        "description": "Silently drop a malformed JSON line",
        "old": "                except json.JSONDecodeError:\n                    result.line_errors += 1\n                    continue",
        "new": "                except json.JSONDecodeError:\n                    continue",
        "expected": "test_corrupt_line_counts_error must fail",
    },
}

TEST_TARGETS = ["tests/test_campaign_store.py", "tests/test_campaign_ledger.py"]


def backup_files(mutations: dict, base_dir: Path) -> dict[str, str]:
    """Snapshot original file contents."""
    backups: dict[str, str] = {}
    for name, info in mutations.items():
        path = base_dir / info["file"]
        if path.exists():
            backups[name] = path.read_text(encoding="utf-8")
    return backups


def restore_files(backups: dict[str, str], base_dir: Path, mutations: dict) -> None:
    """Restore original file contents."""
    for name, original in backups.items():
        path = base_dir / mutations[name]["file"]
        path.write_text(original, encoding="utf-8")


def run_tests() -> bool:
    """Run the scoped suite and return True on success."""
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *TEST_TARGETS, "-x", "-q", "-p", "no:cacheprovider"],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return result.returncode == 0


def main() -> int:
    """Execute baseline, every mutant and restore the source."""
    base_dir = Path(__file__).resolve().parent.parent
    print("=" * 62)
    print("Mutation Testing - Campaign Ledger and Spine")
    print("=" * 62)
    backups = backup_files(MUTATIONS, base_dir)
    try:
        print("\n[1] Baseline (no mutation)...")
        if not run_tests():
            print("  FAIL: Baseline tests do not pass.")
            return 1
        print("  PASS: Baseline green.")
        killed = survived = errors = 0
        for name, info in MUTATIONS.items():
            print(f"\n[2] Mutation: {name}")
            print(f"    {info['description']}")
            path = base_dir / info["file"]
            content = path.read_text(encoding="utf-8")
            if info["old"] not in content:
                print("    SKIP: target text not found")
                errors += 1
                continue
            path.write_text(content.replace(info["old"], info["new"], 1), encoding="utf-8")
            tests_pass = run_tests()
            path.write_text(content, encoding="utf-8")
            if not tests_pass:
                print("    KILLED: mutant detected by the tests.")
                killed += 1
            else:
                print("    SURVIVED: mutant NOT detected.")
                print(f"    Expected: {info['expected']}")
                survived += 1
        print("\n" + "=" * 62)
        print(f"Results: {killed} killed, {survived} survived, {errors} skipped")
        print("ALL MUTANTS KILLED." if survived == 0 else f"WARNING: {survived} survived.")
        print("=" * 62)
        return 0 if survived == 0 else 1
    finally:
        print("\n[3] Restoring originals...")
        restore_files(backups, base_dir, MUTATIONS)


if __name__ == "__main__":
    raise SystemExit(main())
