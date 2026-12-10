import json

import pytest

from modules import reference_corpus
from modules.detection_feed import DetectionFeed
from modules.detection_oracle import DetectionOracle, SigmaRule
from modules.opsec_scorer import GateAction, OpsecContext, OpsecScorerV2


def test_oracle_default_unchanged():
    base = DetectionOracle()
    calibrated = DetectionOracle(calibration={"LAZ-001": 0.05}, calibration_weight=0.0)
    assert (
        base.probability("mimikatz", "sekurlsa::logonpasswords", "credential")
        == calibrated.probability("mimikatz", "sekurlsa::logonpasswords", "credential")
    )


def test_oracle_calibration_can_raise_but_never_lower_risk():
    base = DetectionOracle()
    lower = DetectionOracle(calibration={"LAZ-011": 0.05}, calibration_weight=0.5)
    higher = DetectionOracle(calibration={"LAZ-011": 1.0}, calibration_weight=0.5)
    args = ("bloodhound-python", "-d lab.local", "enum")
    base_p = base.probability(*args)
    lower_p = lower.probability(*args)
    higher_p = higher.probability(*args)
    assert lower_p == pytest.approx(base_p)
    assert higher_p > base_p
    assert 0.0 <= higher_p <= 1.0


def test_oracle_weight_is_clamped():
    oracle = DetectionOracle(calibration={"LAZ-001": 0.05}, calibration_weight=5.0)
    assert oracle._calibration_weight == 1.0


def test_technique_for_rules():
    oracle = DetectionOracle()
    assert oracle.technique_for_rules(["LAZ-001"]) == "T1003.001"
    assert oracle.technique_for_rules(["missing"]) == ""


def test_feed_adjust_v1_and_v2(tmp_path):
    feedback = tmp_path / "feedback.jsonl"
    feedback.write_text(
        "\n".join(
            [
                json.dumps({"rule_id": "LAZ-001", "detected": True}),
                json.dumps({"rule_ids": ["LAZ-002"], "observed": False}),
                json.dumps({"rule_id": "PURPLE-credential", "detected": True}),
                "not json",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    assert feed.adjust_from_feedback(feedback) == 2
    calibration = feed.calibration()
    assert calibration["LAZ-001"] == pytest.approx(2 / 3, abs=1e-4)
    assert calibration["LAZ-002"] == pytest.approx(1 / 3, abs=1e-4)
    assert "PURPLE-credential" not in calibration


def test_feed_without_feedback_is_noop(tmp_path):
    feed = DetectionFeed(cache_dir=tmp_path / "cache")
    assert feed.adjust_from_feedback(tmp_path / "absent.jsonl") == 0
    assert feed.calibration() == {}


def test_opsec_oracle_prior_raises_gate():
    plain = OpsecScorerV2(context=OpsecContext()).assess("ls")
    prior = OpsecScorerV2(context=OpsecContext(oracle_prior=0.9)).assess("ls")
    assert plain.gate_action < GateAction.CONFIRM
    assert prior.gate_action >= GateAction.CONFIRM


def test_opsec_prior_below_threshold_keeps_gate():
    plain = OpsecScorerV2(context=OpsecContext()).assess("ls")
    low = OpsecScorerV2(context=OpsecContext(oracle_prior=0.2)).assess("ls")
    assert low.gate_action == plain.gate_action


def test_coverage_gap():
    events = [
        reference_corpus.ReferenceEvent(ts=1.0, host_id="h", sensor_class="endpoint", technique="T1003.006"),
        reference_corpus.ReferenceEvent(ts=2.0, host_id="h", sensor_class="endpoint", technique="T9999"),
    ]
    rules = [
        SigmaRule("LAZ-X", "mock", "windows/security", "T1003.006", 0.5, ("x",), ("credential",)),
        SigmaRule("LAZ-Y", "mock2", "windows/security", "T5555", 0.5, ("y",), ("credential",)),
    ]
    gap = reference_corpus.coverage_gap(events, rules)
    assert gap["observed_techniques"] == 2
    assert [row["technique"] for row in gap["uncovered"]] == ["T9999"]
    assert gap["unused_rules"] == ["LAZ-Y"]
