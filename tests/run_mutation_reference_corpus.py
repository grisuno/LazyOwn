"""Mutation runner for the reference-corpus and review-hardening contracts.

Targets the modules introduced or repaired during the corpus review:
cloud asset extraction, replay-bypass propagation, ingestion collision
avoidance, detection calibration safety, overlay selection, profile
merge, OPSEC forwarding, spray gating and the store-dir override.

Each mutant is scoped to the test file that pins its behaviour, so a
surviving mutant means that test is not sharp enough to detect the
regression.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MUTATIONS = {
    "cloud_classifies_dc_as_workstation": {
        "file": "modules/reference_cloud.py",
        "description": "Map the domain-controller prefix to workstation",
        "old": '("dc", "domain_controller"),',
        "new": '("dc", "workstation"),',
        "tests": ["tests/test_reference_cloud.py"],
    },
    "cloud_domain_controller_score_halved": {
        "file": "modules/reference_cloud.py",
        "description": "Halve the domain-controller crown-jewel score",
        "old": '"domain_controller": 1.0,',
        "new": '"domain_controller": 0.5,',
        "tests": ["tests/test_reference_cloud.py"],
    },
    "cloud_network_allow_misread": {
        "file": "modules/reference_cloud.py",
        "description": "Count deny rules as allow-inbound",
        "old": ').lower() == "allow":',
        "new": ').lower() == "deny":',
        "tests": ["tests/test_reference_cloud.py"],
    },
    "replay_flag_never_false": {
        "file": "modules/replay_harness.py",
        "description": "Treat replay mode as always active",
        "old": "        if task_id is None:\n            return _REPLAY_DEPTH > 0 or bool(_REPLAY_TASKS)",
        "new": "        if task_id is None:\n            return True",
        "tests": ["tests/test_review_hardening.py"],
    },
    "replay_scope_leaks_across_tasks": {
        "file": "modules/replay_harness.py",
        "description": "Let any active replay scope cover every task",
        "old": "        return _REPLAY_DEPTH > 0 or (bool(key) and key in _REPLAY_TASKS)",
        "new": "        return _REPLAY_DEPTH > 0 or bool(_REPLAY_TASKS)",
        "tests": ["tests/test_review_hardening.py"],
    },
    "crown_jewel_prefix_not_normalized": {
        "file": "modules/loop/prior_overlay.py",
        "description": "Look up only the literal host spelling",
        "old": '    variants = (text, bare, f"{HOST_NODE_PREFIX}{bare}")',
        "new": "    variants = (text,)",
        "tests": ["tests/test_prior_overlay.py"],
    },
    "crown_jewel_prior_poisoned_low": {
        "file": "modules/loop/prior_overlay.py",
        "description": "Cap every loaded crown-jewel score at 0.1",
        "old": "            scores[str(key)] = max(0.0, min(1.0, number))",
        "new": "            scores[str(key)] = min(0.1, number)",
        "tests": ["tests/test_prior_overlay.py"],
    },
    "crown_jewel_non_finite_accepted": {
        "file": "modules/loop/prior_overlay.py",
        "description": "Let a NaN crown-jewel score through the clamp",
        "old": "            if not math.isfinite(number):",
        "new": "            if False:",
        "tests": ["tests/test_prior_overlay.py"],
    },
    "crown_jewel_invalid_log_silent": {
        "file": "modules/loop/prior_overlay.py",
        "description": "Drop the warning for a non-numeric crown-jewel prior",
        "old": "                _log.warning(\"crown-jewel prior %r is not numeric; ignored\", str(key))",
        "new": "                pass",
        "tests": ["tests/test_prior_overlay.py"],
    },
    "calibration_can_lower_risk": {
        "file": "modules/detection_oracle.py",
        "description": "Let calibration lower the detection risk estimate",
        "old": "            probability = max(probability, blended)",
        "new": "            probability = blended",
        "tests": ["tests/test_detection_calibration.py"],
    },
    "calibration_merge_wipes_provenance": {
        "file": "modules/detection_feed.py",
        "description": "Overwrite empirical records from the corpus writer",
        "old": "            if samples > 0:",
        "new": "            if False:",
        "tests": ["tests/test_review_hardening.py"],
    },
    "secrets_treat_nmap_service_ports_as_password": {
        "file": "modules/reference_corpus/normalization.py",
        "description": "Drop the port-tool guard so nmap service ports are redacted",
        "old": '        if token == "-p" and port_tool:\n            continue\n',
        "new": "",
        "tests": ["tests/test_reference_corpus.py"],
    },
    "ingest_drops_path_digest": {
        "file": "modules/reference_corpus/ingestion.py",
        "description": "Drop the per-file path digest so same-named sources collide",
        "old": '    return f"{stem}_{digest}"',
        "new": "    return stem",
        "tests": ["tests/test_review_hardening.py"],
    },
    "feed_calibration_discards_existing": {
        "file": "modules/detection_feed.py",
        "description": "Overwrite calibration instead of merging the existing rules",
        "old": "        merged = self._load_rule_records()",
        "new": "        merged = {}",
        "tests": ["tests/test_review_hardening.py"],
    },
    "oracle_calibration_ignores_disabled": {
        "file": "modules/detection_oracle.py",
        "description": "Apply calibration even when the corpus feature is disabled",
        "old": '    if not settings.get("enabled", True):\n        return {}, 0.0',
        "new": "    if False:\n        return {}, 0.0",
        "tests": ["tests/test_review_hardening.py"],
    },
    "scan_all_keeps_disabled_primary": {
        "file": "modules/chain_registry.py",
        "description": "Never replace a disabled primary row with an enabled overlay",
        "old": "            elif priority > selected[name][0]:",
        "new": "            elif False:",
        "tests": ["tests/test_chain_overlay_dirs.py"],
    },
    "profile_merge_replaces_sections": {
        "file": "modules/orchestrator_config.py",
        "description": "Replace instead of shallow-merging a child mapping section",
        "old": "        if isinstance(value, dict) and isinstance(merged.get(key), dict):",
        "new": "        if False:",
        "tests": ["tests/test_review_hardening.py"],
    },
    "telemetry_opsec_drops_prior": {
        "file": "modules/mediation/telemetry_mediator.py",
        "description": "Drop oracle_prior before forwarding to the scorer",
        "old": "            return assess_opsec(command, rhost=rhost, oracle_prior=oracle_prior)",
        "new": "            return assess_opsec(command, rhost=rhost)",
        "tests": ["tests/test_review_hardening.py"],
    },
    "verb_manifest_cache_key_collapses": {
        "file": "modules/verb_manifest.py",
        "description": "Use the same cache key for merged and explicit modes",
        "old": '    cache_key: object = ("merged", chosen) if merged_mode else chosen',
        "new": "    cache_key: object = chosen",
        "tests": ["tests/test_review_hardening.py"],
    },
    "verb_catalog_drops_overlay_only_dirs": {
        "file": "modules/verb_catalog.py",
        "description": "Ignore overlay dirs when no primary dir is configured",
        "old": "    directories = list(config.extra_addons_dirs)",
        "new": "    directories: list = []",
        "tests": ["tests/test_review_hardening.py"],
    },
    "spray_guard_always_on": {
        "file": "modules/lazy_runner.py",
        "description": "Apply the spray cap regardless of the opt-in flag",
        "old": "        if not guard_on:",
        "new": "        if False:",
        "tests": ["tests/test_review_hardening.py"],
    },
    "store_override_skips_loop_binding": {
        "file": "modules/loop/paths.py",
        "description": "Rebind only the leaf module, not modules.lazy_loop",
        "old": "        loop_module.STORE_DIR = resolved",
        "new": "        pass",
        "tests": ["tests/test_review_hardening.py"],
    },
    "compare_success_gate_disabled": {
        "file": "modules/replay_harness.py",
        "description": "Credit lower-is-better improvements to a failed run",
        "old": "        elif better and key in _LOWER_IS_BETTER and not succeeded:",
        "new": "        elif False:",
        "tests": ["tests/test_replay_harness.py"],
    },
    "crown_jewel_negative_shadows_positive": {
        "file": "modules/loop/prior_overlay.py",
        "description": "Return the first variant instead of the best one",
        "old": "        best = max(best, max(0.0, min(1.0, value)))",
        "new": "        return max(0.0, min(1.0, value))",
        "tests": ["tests/test_prior_overlay.py"],
    },
    "cache_ttl_ignored": {
        "file": "modules/orchestrator_config.py",
        "description": "Serve the cached YAML document forever",
        "old": "                and _CACHE[\"document_path\"] == str(target)\n                and (time.monotonic() - float(_CACHE[\"document_at\"])) < CACHE_TTL_SEC",
        "new": "                and _CACHE[\"document_path\"] == str(target)",
        "tests": ["tests/test_orchestrator_yaml.py"],
    },
    "oracle_failure_breaks_ranking": {
        "file": "modules/lazy_loop.py",
        "description": "Let a failing detection oracle abort candidate ranking",
        "old": "            except Exception as exc:\n                _LOG.warning(\"detection oracle unavailable for %s: %s\", summary[:60], exc)\n                probability = 0.0",
        "new": "            except Exception as exc:\n                raise",
        "tests": ["tests/test_loop_planner_contract.py"],
    },
    "salt_inside_corpus_tree": {
        "file": "modules/reference_corpus/normalization.py",
        "description": "Keep the salt inside the corpus tree that gets exported",
        "old": "    path = salt_path(root)",
        "new": "    path = Path(root) / \"labels\" / \"salt.txt\"",
        "tests": ["tests/test_reference_corpus.py"],
    },
    "capability_test_path_traversal_allowed": {
        "file": "modules/capability_manifest.py",
        "description": "Accept test paths that escape the repository",
        "old": "        return [f\"test path escapes the repository: {test_path}\"]",
        "new": "        return []",
        "tests": ["tests/test_capability_manifest.py"],
    },
    "capability_duplicate_ids_allowed": {
        "file": "modules/capability_manifest.py",
        "description": "Let two addons claim the same capability id",
        "old": "        if capability_id and count > 1:",
        "new": "        if False:",
        "tests": ["tests/test_capability_manifest.py"],
    },
    "addon_trigger_dedup_disabled": {
        "file": "modules/auto_registry.py",
        "description": "List overlay addons twice when they shadow a shipped name",
        "old": "            if key in seen_names:\n                continue",
        "new": "            if False:\n                continue",
        "tests": ["tests/test_review_hardening.py"],
    },
}

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_tests(targets: list[str]) -> bool:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *targets, "-x", "-q", "-p", "no:cacheprovider", "--no-header"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return result.returncode == 0


def main() -> int:
    """Run the baseline, every mutant and restore the sources."""
    print("=" * 62)
    print("Mutation Testing - Reference Corpus / Review Hardening")
    print("=" * 62)
    baseline_files: set[str] = set()
    for info in MUTATIONS.values():
        baseline_files.update(info["tests"])
    originals: dict[str, str] = {}
    try:
        print("\n[1] Baseline (no mutation)...")
        if not _run_tests(sorted(baseline_files)):
            print("  FAIL: Baseline tests do not pass.")
            return 1
        print("  PASS: Baseline green.")
        killed = survived = skipped = 0
        for name, info in MUTATIONS.items():
            print(f"\n[2] Mutation: {name}")
            print(f"    {info['description']}")
            path = REPO_ROOT / info["file"]
            content = originals.get(info["file"]) or path.read_text(encoding="utf-8")
            originals.setdefault(info["file"], content)
            if info["old"] not in content:
                print("    SKIP: target text not found")
                skipped += 1
                continue
            path.write_text(content.replace(info["old"], info["new"], 1), encoding="utf-8")
            try:
                passed = _run_tests(info["tests"])
            finally:
                path.write_text(content, encoding="utf-8")
            if passed:
                print("    SURVIVED: mutant NOT detected.")
                survived += 1
            else:
                print("    KILLED: mutant detected by the tests.")
                killed += 1
        print("\n" + "=" * 62)
        print(f"Results: {killed} killed, {survived} survived, {skipped} skipped")
        print("ALL MUTANTS KILLED." if survived == 0 else f"WARNING: {survived} survived.")
        print("=" * 62)
        return 0 if survived == 0 else 1
    finally:
        print("\n[3] Restoring originals...")
        for name, content in originals.items():
            (REPO_ROOT / name).write_text(content, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
