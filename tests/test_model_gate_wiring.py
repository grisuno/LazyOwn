"""Model feedback telemetry, trust gate wiring and preference export."""

from __future__ import annotations

import json

from modules import model_gate, model_trust
from modules.loop import model_feedback, paths


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(model_trust, "trust_path", lambda: tmp_path / "model_trust.json")


def test_feedback_records_digests_and_joins_task_resolution(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    row = model_feedback.record_call(
        task_id="task-1",
        lane="planner",
        member="m",
        model="llamacpp:local-model",
        ok=True,
        prompt="secret prompt text",
        reply="done confidence: 0.8",
        elapsed_ms=12,
    )
    assert row and row["prompt_digest"] and "secret prompt" not in json.dumps(row)
    assert row["confidence"] == 0.8
    model_feedback.resolve_task("task-1", success=True, score=1.0)
    resolved = model_feedback.resolved_calls()
    assert resolved and resolved[0]["resolved"] is True and resolved[0]["success"] is True
    records = model_feedback.decision_records()
    assert records[0]["confidence"] == 0.8


def test_model_trust_observe_never_blocks_and_calibration_drives_codegen(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    rows = []
    for idx in range(25):
        confidence = 0.9 if idx % 2 == 0 else 0.1
        rows.append(
            {
                "kind": "call",
                "task_id": f"t{idx}",
                "lane": "worker",
                "member": "good" if idx % 2 == 0 else "bad",
                "model": "llamacpp:local-model",
                "ok": True,
                "confidence": confidence,
            }
        )
        rows.append(
            {
                "kind": "resolve",
                "task_id": f"t{idx}",
                "success": idx % 2 == 0,
                "score": 1.0 if idx % 2 == 0 else 0.0,
            }
        )
    monkeypatch.setattr(
        model_trust,
        "_config",
        lambda: {
            "enabled": True,
            "enforce": False,
            "min_samples": 20,
            "max_ece": model_trust.DEFAULT_MAX_ECE,
            "max_brier": model_trust.DEFAULT_MAX_BRIER,
            "min_member_calls": 5,
            "min_member_success": 0.25,
        },
    )
    report = model_trust.build_report(rows=rows)
    assert report["samples"] == 25
    assert report["calibrated"] is True
    assert model_trust.member_allowed("bad", report=report) is True
    monkeypatch.setattr(
        model_trust,
        "_config",
        lambda: {"enabled": True, "enforce": True, "min_samples": 20, "min_member_calls": 5, "min_member_success": 0.25},
    )
    enforced_report = model_trust.build_report(rows=rows)
    monkeypatch.setattr(model_trust, "refresh", lambda *a, **k: enforced_report)
    assert model_trust.member_allowed("bad", report=enforced_report) is False
    assert model_trust.member_allowed("good", report=enforced_report) is True
    assert model_trust.calibrated_codegen_allowed([{"name": "good"}]) is True
    verdict = model_trust.adjust_token_verdict({"action": "continue", "reason": ""})
    assert "model_trust" in verdict


def test_export_preferences_dpo_and_kto(tmp_path):
    pairs = [
        {"prompt": "fix it", "chosen": "fixed()", "rejected": "broken()"},
        {"prompt": "noop", "chosen": "same", "rejected": "same"},
    ]
    dpo = model_gate.export_preferences(pairs, tmp_path / "dpo", kind="dpo")
    assert dpo["pairs"] == 1 and dpo["skipped"] == 1
    assert (tmp_path / "dpo" / "dpo_train.jsonl").read_text(encoding="utf-8").strip()
    kto = model_gate.export_preferences(pairs, tmp_path / "kto", kind="kto")
    assert kto["rows"] == 2
    lines = (tmp_path / "kto" / "kto_train.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert json.loads(lines[0])["label"] is True
    assert json.loads(lines[1])["label"] is False
