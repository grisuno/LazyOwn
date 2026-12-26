"""Regression contract tests for the review hardening pass.

Each test pins one bug fixed during the boy-scout review: dead OPSEC
gate, spray throttle on by default, replay bypass not crossing threads,
detection budget skipped without RL yields, calibration wipe, overlay
directory regressions, cache-key collisions and profile sections dropped
by the merge.
"""

from __future__ import annotations

import json
import threading

import pytest

from modules import detection_feed, replay_harness
from modules.detection_feed import DetectionFeed


def test_replay_flag_crosses_worker_threads():
    seen: list[bool] = []
    assert replay_harness.replay_active() is False
    with replay_harness.replay_mode():
        worker = threading.Thread(target=lambda: seen.append(replay_harness.replay_active()))
        worker.start()
        worker.join()
        assert seen == [True]
        assert replay_harness.replay_active() is True
    assert replay_harness.replay_active() is False


def test_replay_scope_is_per_task():
    assert replay_harness.replay_active("task-a") is False
    with replay_harness.replay_mode("task-a"):
        assert replay_harness.replay_active("task-a") is True
        assert replay_harness.replay_active("task-b") is False
        assert replay_harness.replay_active() is True
    assert replay_harness.replay_active("task-a") is False
    assert replay_harness.replay_active() is False


def test_replay_scope_is_visible_from_worker_threads():
    seen: list[tuple[bool, bool]] = []
    with replay_harness.replay_mode("task-a"):
        worker = threading.Thread(
            target=lambda: seen.append((replay_harness.replay_active("task-a"), replay_harness.replay_active("task-b")))
        )
        worker.start()
        worker.join()
    assert seen == [(True, False)]


def test_replay_flag_is_depth_counted():
    with replay_harness.replay_mode():
        with replay_harness.replay_mode():
            assert replay_harness.replay_active() is True
        assert replay_harness.replay_active() is True
    assert replay_harness.replay_active() is False


def test_spray_guard_is_off_by_default(monkeypatch):
    from modules import lazy_runner, orchestrator_config

    monkeypatch.setattr(orchestrator_config, "limits", lambda: {})
    assert lazy_runner._spray_guard_enabled() is False


def test_spray_guard_reads_opt_in(monkeypatch):
    from modules import lazy_runner, orchestrator_config

    monkeypatch.setattr(orchestrator_config, "limits", lambda: {"spray_guard_enabled": True})
    assert lazy_runner._spray_guard_enabled() is True


def _build_executor(monkeypatch, guard_on: bool, audit=None):
    import utils
    from modules import auto_registry, lazy_runner

    monkeypatch.setattr(lazy_runner, "_spray_guard_enabled", lambda: guard_on)
    monkeypatch.setattr(utils, "resolve_alias", lambda _shell, command: command)
    monkeypatch.setattr(auto_registry, "is_routable_command", lambda _text: False)
    monkeypatch.setattr(auto_registry, "execute_streaming", lambda text, on_output=None, timeout_sec=None: "dispatched")
    monkeypatch.setattr(auto_registry, "execute_shell_verb", lambda *a, **k: "dispatched")
    return lazy_runner.build_executor(None, lazy_runner.LoopRunConfig(), lambda _s: None, {"flag": False}, audit=audit)


def test_executor_does_not_throttle_spray_commands_when_guard_off(monkeypatch):
    lazy_runner_executor = _build_executor(monkeypatch, guard_on=False)
    for _ in range(25):
        assert lazy_runner_executor("hydra -l admin -P rockyou.txt 10.0.0.5") == "dispatched"


def test_executor_throttles_when_guard_opted_in(monkeypatch):
    from modules import lazy_runner
    from modules.loop_guardrails import SprayBurstLimiter

    lazy_runner.configure_spray_limiter(SprayBurstLimiter(max_attempts=1, window_sec=60))
    try:
        executor = _build_executor(monkeypatch, guard_on=True)
        assert executor("hydra -l admin -P rockyou.txt 10.0.0.5") == "dispatched"
        assert executor("hydra -l admin -P rockyou.txt 10.0.0.5").startswith("execution failed: spray rate limited")
    finally:
        lazy_runner.configure_spray_limiter(None)


def test_spray_throttle_is_written_to_audit(monkeypatch):
    from modules import lazy_runner
    from modules.loop_guardrails import SprayBurstLimiter

    events: list[tuple] = []

    class Audit:
        def record_command(self, command, outcome, duration):
            events.append(("command", outcome))

        def blocked(self, source, reason, command="", worker="", intent=0):
            events.append(("blocked", source, command))

    lazy_runner.configure_spray_limiter(SprayBurstLimiter(max_attempts=1, window_sec=60))
    try:
        executor = _build_executor(monkeypatch, guard_on=True, audit=Audit())
        assert executor("hydra -l admin -P rockyou.txt 10.0.0.5") == "dispatched"
        assert executor("hydra -l admin -P rockyou.txt 10.0.0.5").startswith("execution failed: spray rate limited")
    finally:
        lazy_runner.configure_spray_limiter(None)
    blocked = [event for event in events if event[0] == "blocked"]
    assert blocked and blocked[0][1] == "spray_guard"


def test_feed_empty_feedback_keeps_existing_calibration(tmp_path):
    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    feed.write_calibration({"LAZ-001": 0.9})
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert feed.adjust_from_feedback(empty) == 0
    assert feed.calibration()["LAZ-001"] == pytest.approx(0.9)


def test_feed_purple_only_feedback_keeps_existing_calibration(tmp_path):
    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    feed.write_calibration({"LAZ-002": 0.8})
    feedback = tmp_path / "feedback.jsonl"
    feedback.write_text(json.dumps({"rule_id": "PURPLE-credential", "detected": True}) + "\n", encoding="utf-8")
    assert feed.adjust_from_feedback(feedback) == 0
    assert feed.calibration()["LAZ-002"] == pytest.approx(0.8)


def test_feed_merges_new_rule_into_existing_calibration(tmp_path):
    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    feed.write_calibration({"LAZ-009": 0.5})
    feedback = tmp_path / "feedback.jsonl"
    feedback.write_text(json.dumps({"rule_id": "LAZ-001", "detected": True}) + "\n", encoding="utf-8")
    assert feed.adjust_from_feedback(feedback) == 1
    calibration = feed.calibration()
    assert calibration["LAZ-001"] == pytest.approx(2 / 3, abs=1e-4)
    assert calibration["LAZ-009"] == pytest.approx(0.5)


def test_feed_corpus_calibration_keeps_empirical_provenance(tmp_path):
    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    feedback = tmp_path / "feedback.jsonl"
    feedback.write_text(json.dumps({"rule_id": "LAZ-001", "detected": True}) + "\n", encoding="utf-8")
    assert feed.adjust_from_feedback(feedback) == 1
    feed.write_calibration({"LAZ-001": 0.2, "LAZ-009": 0.5})
    calibration = feed.calibration()
    assert calibration["LAZ-001"] == pytest.approx(2 / 3, abs=1e-4)
    assert calibration["LAZ-009"] == pytest.approx(0.5)
    records = feed._load_rule_records()
    assert records["LAZ-001"]["samples"] == 1
    assert records["LAZ-001"]["corpus_probability"] == pytest.approx(0.2)
    assert records["LAZ-009"]["source"] == "corpus"


def test_feed_tolerates_non_utf8_feedback(tmp_path):
    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    corrupt = tmp_path / "bad.jsonl"
    corrupt.write_bytes(b"\xff\xfe\x00not utf8")
    assert feed.adjust_from_feedback(corrupt) == 0


def test_configured_calibration_respects_corpus_disabled(monkeypatch, tmp_path):
    import modules.orchestrator_config as orchestrator_config
    from modules import detection_oracle

    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    feed.write_calibration({"LAZ-001": 0.9})
    monkeypatch.setattr(detection_feed, "get_feed", lambda: feed)

    monkeypatch.setattr(
        orchestrator_config,
        "reference_corpus_config",
        lambda: {"enabled": False, "calibration_weight": 0.5},
    )
    assert detection_oracle._configured_calibration() == ({}, 0.0)

    monkeypatch.setattr(
        orchestrator_config,
        "reference_corpus_config",
        lambda: {"enabled": True, "calibration_weight": 0.5},
    )
    calibration, weight = detection_oracle._configured_calibration()
    assert weight == pytest.approx(0.5)
    assert calibration["LAZ-001"] == pytest.approx(0.9)


def test_verb_manifest_cache_separates_merged_mode():
    from modules import verb_manifest

    verb_manifest._CACHE.update({"at": 0.0, "path": None, "manifests": None})
    verb_manifest.manifests()
    assert verb_manifest._CACHE["path"] == ("merged", verb_manifest.DEFAULT_MANIFEST_PATH)
    verb_manifest.manifests(verb_manifest.DEFAULT_MANIFEST_PATH)
    assert verb_manifest._CACHE["path"] == verb_manifest.DEFAULT_MANIFEST_PATH


def test_verb_catalog_keeps_overlay_dirs_without_primary(tmp_path):
    from modules import verb_catalog

    overlay = tmp_path / "overlay"
    overlay.mkdir()
    (overlay / "extra.yaml").write_text(
        "name: extra_probe\nenabled: true\ndescription: probe\ncategory: 02. Scanning & Enumeration\n",
        encoding="utf-8",
    )
    config = verb_catalog.VerbCatalogConfig(addons_dir=None, extra_addons_dirs=(overlay,))
    discoveries = verb_catalog._addon_discoveries(config)
    assert any("extra_probe" in key for key in discoveries)


def test_store_dir_override_restores_both_bindings(tmp_path):
    import modules.lazy_loop as lazy_loop
    from modules.loop import paths

    original = paths.STORE_DIR
    original_loop = lazy_loop.STORE_DIR
    target = tmp_path / "store"
    with paths.store_dir_override(target):
        assert paths.STORE_DIR == target.resolve()
        assert lazy_loop.STORE_DIR == target.resolve()
    assert paths.STORE_DIR == original
    assert lazy_loop.STORE_DIR == original_loop


def test_iter_addon_triggers_dedupes_overlay_names(monkeypatch, tmp_path):
    from modules import auto_registry, external_assets

    primary = tmp_path / "a"
    overlay = tmp_path / "b"
    for directory in (primary, overlay):
        directory.mkdir()
        (directory / "dup.yaml").write_text("name: duplicate\ntrigger:\n  - http\n", encoding="utf-8")
    monkeypatch.setattr(external_assets, "addon_dirs", lambda *_a, **_k: [primary, overlay])
    triggers = auto_registry.iter_addon_triggers()
    names = [name for name, _tokens in triggers]
    assert names.count("duplicate") == 1


def test_ingest_keeps_same_named_sources_distinct(tmp_path, monkeypatch):
    from modules import reference_corpus

    root = tmp_path / "corpus"
    for branch in ("a", "b"):
        directory = root / "raw" / branch
        directory.mkdir(parents=True)
        (directory / "events.ndjson").write_text(
            json.dumps({"@timestamp": "2026-01-01T00:00:00Z", "host": {"name": branch}, "technique": "T1001"}) + "\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(reference_corpus, "reference_corpus_config", lambda: {"enabled": True, "pseudonymize": True})
    report = reference_corpus.ingest(root)
    assert report.written == 2
    assert len(list(reference_corpus.read_events(root))) == 2


def test_profile_merge_carries_arbitrary_sections():
    from modules import orchestrator_config

    merged = orchestrator_config._merge_profile(
        {"local_llm": {"slots": 1}, "reference_corpus": {"enabled": True}},
        {"local_llm": {"local_only": True}},
    )
    assert merged["local_llm"] == {"slots": 1, "local_only": True}
    assert merged["reference_corpus"] == {"enabled": True}


def test_local_first_profile_forces_local_only():
    from modules import orchestrator_config

    orchestrator_config.reset()
    assert orchestrator_config.profile_config("local-first")["local_llm"]["local_only"] is True


def test_opsec_oracle_prior_stage_param_reachable():
    from modules import orchestrator_config

    orchestrator_config.reset()
    assert "use_oracle_prior" in orchestrator_config.stage_params("opsec_gate")


def test_telemetry_assess_opsec_accepts_oracle_prior(monkeypatch):
    from modules.mediation import telemetry_mediator

    captured: dict = {}

    def fake_assess(command, rhost="", oracle_prior=0.0):
        captured.update({"command": command, "rhost": rhost, "oracle_prior": oracle_prior})
        return {"gate": "allow"}

    import modules.loop_ai_bridge as bridge

    monkeypatch.setattr(bridge, "assess_opsec", fake_assess)
    mediator = telemetry_mediator.TelemetryMediator()
    assert mediator.assess_opsec("id", rhost="10.0.0.5", oracle_prior=0.9) == {"gate": "allow"}
    assert captured == {"command": "id", "rhost": "10.0.0.5", "oracle_prior": 0.9}


def test_compressloader_checkin_wait_covers_late_first_checkin():
    from modules import lazy_handoff

    assert lazy_handoff._COMPRESSLOADER_CHECKIN_WAIT_S >= 300.0


def test_deliver_windows_beacon_ignores_other_live_beacon(tmp_path, monkeypatch):
    from modules import lazy_handoff

    calls: list[str] = []

    def fail_agent(*args, **kwargs):
        calls.append("agent")
        return False

    def fail_loader(*args, **kwargs):
        calls.append("loader")
        return False

    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_agent", fail_agent)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader", fail_loader)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_cve22077", lambda *a, **k: False)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_only", lambda *a, **k: False)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_mutation", lambda *a, **k: False)
    monkeypatch.setattr(lazy_handoff, "_handoff_client_id", lambda target: "beacon_wanted")
    monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *a, **k: "")
    monkeypatch.setattr(lazy_handoff, "_beacon_checkin", lambda target, sessions, payload, cid="": ("beacon_old", ""))
    monkeypatch.setattr(lazy_handoff, "_checkin_is_live", lambda stamp: True)

    result = lazy_handoff._deliver_windows_beacon({}, lambda line: None, tmp_path, "10.0.0.9", 1.0)

    assert result == ""
    assert calls == ["agent", "loader"]


def test_deliver_windows_beacon_uses_expected_checkin_after_wait(tmp_path, monkeypatch):
    from modules import lazy_handoff

    calls: list[str] = []

    def ok_agent(*args, **kwargs):
        calls.append("agent")
        return True

    def forbidden_loader(*args, **kwargs):
        calls.append("loader")
        raise AssertionError("fallback must not run after a late check-in")

    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_agent", ok_agent)
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader", forbidden_loader)
    monkeypatch.setattr(lazy_handoff, "_handoff_client_id", lambda target: "beacon_wanted")
    monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *a, **k: "")
    monkeypatch.setattr(lazy_handoff, "_expected_beacon_live", lambda *a, **k: "beacon_wanted")

    result = lazy_handoff._deliver_windows_beacon({}, lambda line: None, tmp_path, "10.0.0.9", 1.0)

    assert result == "beacon_wanted"
    assert calls == ["agent"]


def test_replay_scope_cleared_after_exception():
    with pytest.raises(RuntimeError):
        with replay_harness.replay_mode("task-a"):
            raise RuntimeError("boom")
    assert replay_harness.replay_active("task-a") is False
    assert replay_harness.replay_active() is False
