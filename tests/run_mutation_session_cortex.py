"""Mutation runner for the session cortex contract.

Each mutant removes one guarantee: output exclusion, prior provenance,
durable fusion dedupe, change detection or memory text. The scoped suite
must fail.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MUTATIONS = {
    "exclusion_disabled": {
        "file": "modules/session_cortex.py",
        "description": "Index the cortex's own database and manifest",
        "old": '            if rel == prefix or rel.startswith(prefix if prefix.endswith("/") else f"{prefix}/"):\n                return True',
        "new": "            if False:\n                return True",
        "expected": "test_index_writes_manifest_and_fuses_summaries must fail",
    },
    "prior_disabled": {
        "file": "modules/session_cortex.py",
        "description": "Tag historical artefacts as current-campaign evidence",
        "old": '            return "prior"',
        "new": '            return "campaign"',
        "expected": "test_runtime_start_tags_prior_memory must fail",
    },
    "fusion_dedupe_disabled": {
        "file": "modules/session_cortex.py",
        "description": "Fuse the same artefact on every pass",
        "old": "        if already_fused:\n            return entry",
        "new": "        if False:\n            return entry",
        "expected": "test_index_is_idempotent must fail",
    },
    "change_detection_disabled": {
        "file": "modules/session_cortex.py",
        "description": "Never report a changed artefact",
        "old": '            changed=digest != str(stored.get("sha256", "")),',
        "new": "            changed=False,",
        "expected": "test_changed_artifact_is_refused must fail",
    },
    "memory_text_disabled": {
        "file": "modules/session_cortex.py",
        "description": "Store empty memory facts",
        "old": '    return " ".join(part for part in parts if part).strip()[:2000]',
        "new": '    return ""',
        "expected": "test_memory_recalls_campaign_facts must fail",
    },
}

TEST_TARGETS = ["tests/test_session_cortex.py"]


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
    print("Mutation Testing - Session Cortex")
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
