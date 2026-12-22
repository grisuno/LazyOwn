"""Scenario experience, EDR feedback and epoch learning-curve contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from modules.apt_distil import distill, epochs, fingerprint, prompt, ranker, store


@pytest.fixture()
def distil_db(tmp_path, monkeypatch):
    db = tmp_path / "experience.db"
    monkeypatch.setenv(store.ENV_DB, str(db))
    return db


def test_fingerprint_is_stable_across_target_ips_and_conditioned_on_edr():
    first = fingerprint.scenario_fingerprint(
        {"goal": "pwn 10.0.0.5", "scope": [{"kind": "ip", "value": "10.0.0.5"}]},
        gym_id="first_blood_web",
        scenario="dvwa",
        edr_profile="wazuh",
        services=["http:Apache 2.4.49", "ssh"],
    )
    second = fingerprint.scenario_fingerprint(
        {"goal": "pwn 10.9.9.9", "scope": [{"kind": "ip", "value": "10.9.9.9"}]},
        gym_id="first_blood_web",
        scenario="dvwa",
        edr_profile="wazuh",
        services=["http:Apache 2.4.49", "ssh"],
    )
    assert first["scenario_key"] == second["scenario_key"]
    assert first["services"] == ["http:apache_2_4_49", "ssh"]
    other_edr = fingerprint.scenario_fingerprint({}, gym_id="first_blood_web", scenario="dvwa", edr_profile="defender")
    assert other_edr["scenario_key"] != first["scenario_key"]
    assert first["fingerprint_parts"][0] == "first_blood_web"


def test_normalize_action_masks_secrets_and_targets():
    left = fingerprint.normalize_action_id("curl -s http://10.0.0.5/login?password=hunter2 --token=abc")
    right = fingerprint.normalize_action_id("curl -s http://10.9.9.9/login?password=other --token=xyz")
    assert "10.0.0.5" not in left and "hunter2" not in left
    assert left == right
    assert "{host}" in left or "{redacted}" in left


def test_store_is_idempotent_and_aggregates_success_and_detection(distil_db):
    row = {
        "task_id": "t0001",
        "intent_id": 3,
        "scenario_key": "gym:abc",
        "gym_id": "gym",
        "edr_profile": "wazuh",
        "phase": "exploit",
        "action_kind": "verb",
        "action_id": "sqlmap -u {host}",
        "outcome": "success",
        "success": True,
        "detected": False,
        "wall_seconds": 12.0,
        "commands": 2,
        "tokens": 100,
        "evidence_digest": "d1",
    }
    assert store.record_attempt(row) is True
    assert store.record_attempt(row) is False
    detected = dict(row, task_id="t0002", outcome="failure", success=False, detected=True, evidence_digest="d2")
    assert store.record_attempt(detected) is True
    rows = store.action_stats("gym:abc")
    assert len(rows) == 1
    assert rows[0]["attempts"] == 2
    assert rows[0]["successes"] == 1
    assert rows[0]["detections"] == 1
    assert rows[0]["detection_rate"] == 0.5
    summary = store.scenario_summary("gym:abc")
    assert summary["attempts"] == 2 and summary["detections"] == 1
    assert store.task_detections("t0002") == 1


def test_ranker_prefers_proven_low_detection_action():
    rows = [
        {
            "action_id": "noisy",
            "attempts": 10,
            "successes": 9,
            "failures": 1,
            "detections": 8,
            "avg_wall_seconds": 20,
            "avg_commands": 2,
            "avg_tokens": 100,
        },
        {
            "action_id": "clean",
            "attempts": 10,
            "successes": 9,
            "failures": 1,
            "detections": 0,
            "avg_wall_seconds": 20,
            "avg_commands": 2,
            "avg_tokens": 100,
        },
    ]
    ranked = ranker.rank_actions(rows)
    assert [row["action_id"] for row in ranked] == ["clean", "noisy"]
    assert ranker.beta_mean(9, 10) == pytest.approx(10 / 12)


def test_prompt_block_shows_proven_and_avoided_actions(distil_db):
    fingerprint_row = {"scenario_key": "gym:abc", "gym_id": "gym", "edr_profile": "wazuh"}
    store.record_attempts(
        [
            {
                **fingerprint_row,
                "task_id": "t1",
                "action_kind": "verb",
                "action_id": "sqlmap -u {host}",
                "outcome": "success",
                "success": True,
                "evidence_digest": "a",
            },
            {
                **fingerprint_row,
                "task_id": "t2",
                "action_kind": "verb",
                "action_id": "nikto -h {host}",
                "outcome": "failure",
                "success": False,
                "detected": True,
                "evidence_digest": "b",
            },
        ]
    )
    block = prompt.render_block("gym:abc", action_kind="verb")
    assert "proven sqlmap" in block
    assert "avoid nikto" in block or "det det" in block.lower()


def test_ingest_task_extracts_success_failure_and_intents(tmp_path, monkeypatch, distil_db):
    import core.config as config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.lazy_loop import ExplorationGraph
    from modules.loop import paths as loop_paths
    from modules.loop import state_db

    monkeypatch.setattr(config, "load_payload", lambda: {"loop_fact_gate": False})
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / "lazy" / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    engine = LazyEngine()
    task_id = engine.create_task("prove the web path on 10.0.0.5")["task_id"]
    graph = ExplorationGraph(task_id)
    intent = graph.add_node("intent", "probe web login on 10.0.0.5", state="done")
    finding = graph.add_node("finding", "SQLi login", state="done", meta={"severity": "high"})
    graph.add_edge(intent.node_id, finding.node_id, "proves")
    sessions = tmp_path / "sessions"
    (sessions / "run").mkdir(parents=True)
    (sessions / "run" / f"exp_{task_id}.json").write_text("{}", encoding="utf-8")
    traffic = [
        {"command": "sqlmap -u http://10.0.0.5/login --batch", "output": "parameter is vulnerable", "digest": "d1"},
        {"command": "curl http://10.0.0.5/missing", "output": "connection refused", "digest": "d2"},
    ]
    (sessions / "run" / f"traffic_{task_id}.jsonl").write_text(
        "\n".join(json.dumps(row) for row in traffic) + "\n", encoding="utf-8"
    )
    result = distill.ingest_task(
        task_id, sessions_dir=sessions, context={"gym_id": "first_blood_web", "edr_profile": "wazuh"}
    )
    assert result["stored"] >= 3
    rows = store.list_attempts(result["scenario_key"])
    ids = {row["action_id"] for row in rows}
    assert any("sqlmap" in item for item in ids)
    assert any("curl" in item for item in ids)
    assert any(item == "probe web login on {host}" for item in ids)


def test_record_edr_text_records_alerts_and_clean_text_is_empty(distil_db, tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    text = "2026-12-17 Security Microsoft-Windows-Windows Defender alert: Trojan blocked quarantined\n"
    result = distill.record_edr_text("t1", text, activity="payload.exe", edr_profile="defender")
    assert result["detected"] is True and result["recorded"] == 1
    clean = distill.record_edr_text("t2", "service started normally\n", activity="cmd", edr_profile="defender")
    assert clean["detected"] is False and clean["recorded"] == 0


def test_terminal_task_outcome_persists_apt_distil_attempts(tmp_path, monkeypatch, distil_db):
    import core.config as config
    import modules.lazy_loop as loop
    from modules.lazy_engine import LazyEngine
    from modules.loop import paths as loop_paths
    from modules.loop import state_db

    monkeypatch.setattr(config, "load_payload", lambda: {"loop_fact_gate": False})
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / "lazy" / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    engine = LazyEngine()
    task_id = engine.create_task("prove the web path")["task_id"]
    sessions = tmp_path / "sessions"
    (sessions / "run").mkdir(parents=True)
    (sessions / "run" / f"exp_{task_id}.json").write_text("{}", encoding="utf-8")
    (sessions / "run" / f"traffic_{task_id}.jsonl").write_text(
        json.dumps({"command": "id", "output": "uid=0(root)", "digest": "d1"}) + "\n", encoding="utf-8"
    )
    from modules.loop import task_outcome

    outcome = task_outcome.persist(task_id)
    assert outcome["task_id"] == task_id
    assert store.task_attempt_count(task_id) >= 1


def test_run_epochs_tracks_learning_curve_and_persists(tmp_path, distil_db):
    wall = iter([120.0, 80.0, 45.0])
    det = iter([4, 2, 0])
    report = epochs.run_epochs(
        "first_blood_web",
        3,
        lambda epoch: {
            "_direct": True,
            "status": "done",
            "success": True,
            "wall_seconds": next(wall),
            "commands": 10 - epoch,
            "commands_ok": 10 - epoch,
            "commands_failed": 0,
            "detection_alerts": next(det),
            "findings": 1,
        },
        definition={"scenario": "dvwa", "objective": "dump users"},
        report_dir=tmp_path / "epochs",
    )
    assert report["epochs"] == 3
    assert report["faster"] is True
    assert report["less_detected"] is True
    assert report["delta_wall_seconds"] == -75.0
    assert report["wall_curve"] == [120.0, 80.0, 45.0]
    stored = json.loads(Path(report["report_path"]).read_text(encoding="utf-8"))
    assert stored["gym_id"] == "first_blood_web"
    text = epochs.render_summary(report)
    assert "epoch 1:" in text and "report:" in text


def test_run_epochs_captures_failed_epoch_without_aborting(distil_db, tmp_path):
    def _boom(epoch):
        if epoch == 2:
            raise RuntimeError("break")
        return {"_direct": True, "success": True, "wall_seconds": 10.0, "commands": 1}

    report = epochs.run_epochs("g", 3, _boom, persist=False)
    assert report["epochs"] == 3
    assert report["rows"][1]["status"] == "error"
    assert "break" in report["rows"][1]["error"]


def test_run_gym_epochs_dry_run_uses_chain_and_records_attempts(tmp_path, distil_db):
    report = epochs.run_gym_epochs(
        "first_blood_smb",
        count=2,
        dry_run=True,
        report_dir=tmp_path / "epochs",
    )
    assert report["epochs"] == 2
    assert all(row["status"] == "dry-run" for row in report["rows"])
    assert all(row["commands"] >= 1 for row in report["rows"])
    assert store.action_stats(path=distil_db)


def test_terminal_outcome_records_active_gym_epoch_idempotently(tmp_path, monkeypatch, distil_db):
    import core.config as config
    import modules.lazy_loop as loop
    from modules import gym_registry
    from modules.apt_distil import epochs as apt_epochs
    from modules.apt_distil import fingerprint as apt_fp
    from modules.lazy_engine import LazyEngine
    from modules.loop import paths as loop_paths
    from modules.loop import state_db

    monkeypatch.setattr(config, "load_payload", lambda: {"loop_fact_gate": False})
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path / "lazy")
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / "lazy" / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    monkeypatch.setattr(
        gym_registry,
        "get_active_runs",
        lambda selector="", operator="": [
            {
                "run_id": "gym0001",
                "challenge_id": "ad-training-lab",
                "target": "192.168.56.10",
                "status": "active",
            }
        ],
    )
    monkeypatch.setattr(
        gym_registry,
        "load_definitions",
        lambda *args, **kwargs: {"ad-training-lab": {"id": "ad-training-lab", "scenario": "ad-training-lab"}},
    )
    monkeypatch.setattr(apt_fp, "_services_from_world_model", lambda *args, **kwargs: [])
    monkeypatch.setattr(apt_epochs, "EPOCHS_DIR", tmp_path / "epochs")
    engine = LazyEngine()
    task_id = engine.create_task("compromise the AD DC at 192.168.56.10")["task_id"]
    engine.ensure_target(task_id, "192.168.56.10", "loop target")
    engine.store.set_status(task_id, "exhausted")
    sessions = tmp_path / "sessions"
    (sessions / "run").mkdir(parents=True)
    (sessions / "run" / f"exp_{task_id}.json").write_text("{}", encoding="utf-8")
    (sessions / "run" / f"traffic_{task_id}.jsonl").write_text(
        json.dumps({"command": "id", "output": "uid=0(root)", "digest": "d1"}) + "\n",
        encoding="utf-8",
    )
    from modules.loop import task_outcome

    outcome = task_outcome.persist(task_id)
    assert outcome["task_id"] == task_id
    path = apt_epochs.EPOCHS_DIR / "ad_training_lab" / apt_epochs.AUTO_EPOCHS_FILENAME
    assert path.is_file()
    first = json.loads(path.read_text(encoding="utf-8"))
    assert first["gym_id"] == "ad-training-lab" and first["epochs"] == 1
    assert first["rows"][0]["task_id"] == task_id and first["rows"][0]["status"] == "exhausted"
    assert first["rows"][0]["scenario_key"].startswith("ad_training_lab")
    task_outcome.persist(task_id)
    second = json.loads(path.read_text(encoding="utf-8"))
    assert second["epochs"] == 1 and len(second["rows"]) == 1
    recent = apt_epochs.recent_reports(limit=5, report_dir=tmp_path / "epochs")
    assert any(row["gym_id"] == "ad-training-lab" and row["epochs"] == 1 for row in recent)


def _install_fake_chain_runner(monkeypatch, result):
    import modules.chain_runner as chain_runner

    class _FakeRunner:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            return result

    monkeypatch.setattr(chain_runner, "ChainRunner", _FakeRunner)


def test_run_gym_epochs_uses_finalization_verdict_and_phase_summary(tmp_path, distil_db, monkeypatch):
    from modules.chain_runner import ChainRunResult, StepOutcome

    result = ChainRunResult(
        name="gym_metasploitable_samba_usermap",
        target="10.0.0.5",
        ok=True,
        run_id="run-1",
        started_at=10.0,
        finished_at=12.5,
        steps=[
            StepOutcome(id="recon", run="echo recon", phase="recon", status="ok", output="found"),
            StepOutcome(id="exploit-ok", run="echo exploit", phase="exploit", status="ok", output=""),
            StepOutcome(id="exploit-fail", run="echo fail", phase="exploit", status="failed", output=""),
        ],
        finalization={"verdict": "partial", "evidence_verified": False},
    )
    _install_fake_chain_runner(monkeypatch, result)
    report = epochs.run_gym_epochs(
        "first_blood_smb",
        count=1,
        target="10.0.0.5",
        report_dir=tmp_path / "epochs",
    )
    row = report["rows"][0]
    assert row["success"] is False
    assert row["status"] == "partial"
    assert row["verdict"] == "partial"
    assert row["phase_verdicts"]["recon"] == {"verdict": "achieved", "steps": 1, "ok": 1, "failed": 0}
    assert row["phase_verdicts"]["exploit"] == {"verdict": "partial", "steps": 2, "ok": 1, "failed": 1}
    assert "phases: recon=achieved exploit=partial" in epochs.render_summary(report)


def test_run_gym_epochs_marks_achieved_only_with_finalized_evidence(tmp_path, distil_db, monkeypatch):
    from modules.chain_runner import ChainRunResult, StepOutcome

    result = ChainRunResult(
        name="gym_metasploitable_samba_usermap",
        target="10.0.0.5",
        ok=True,
        run_id="run-2",
        started_at=20.0,
        finished_at=21.0,
        steps=[StepOutcome(id="recon", run="echo recon", phase="recon", status="ok", output="found")],
        finalization={"verdict": "achieved", "evidence_verified": True},
    )
    _install_fake_chain_runner(monkeypatch, result)
    report = epochs.run_gym_epochs(
        "first_blood_smb",
        count=1,
        target="10.0.0.5",
        report_dir=tmp_path / "epochs",
    )
    row = report["rows"][0]
    assert row["success"] is True
    assert row["status"] == "done"
    assert row["verdict"] == "achieved"
    assert row["phase_verdicts"]["recon"]["verdict"] == "achieved"
