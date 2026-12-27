"""OPSEC risk budget, phase-aware oracle and pacing contracts."""

from __future__ import annotations

import time

import pytest

from modules.loop import paths, risk_budget
from modules.loop.triage_scheduler import TriageScheduler


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    return tmp_path


def test_phase_inference_and_oracle_category():
    assert risk_budget.phase_for("dump lsass and kerberoast credentials") == "credential"
    assert risk_budget.oracle_category("credential") == "credential"
    assert risk_budget.phase_for("nmap -sV target") == "recon"
    assert risk_budget.oracle_category("recon") == "recon"
    assert risk_budget.phase_for("nonsense", fallback="lateral") == "lateral"
    assert risk_budget.oracle_category("c2") == "intrusion"


def test_sensor_factor_uses_real_profile():
    edr = risk_budget.sensor_factor({"dimensions": {"sensor": "defender"}})
    assert edr["edr_present"] is True and edr["factor"] > 1.0
    none = risk_budget.sensor_factor({"dimensions": {"sensor": "no_edr"}})
    assert none["edr_present"] is False and none["factor"] < 1.0
    contradicted = risk_budget.sensor_factor(
        {"dimensions": {"sensor": "defender"}, "contradicted_services": [{"host": "10.0.0.1"}]}
    )
    assert contradicted["factor"] < edr["factor"]


def test_cache_and_assessment_use_real_phase_category():
    seen = {}
    profile = {"dimensions": {"sensor": "defender"}}

    def _annotate(command, category):
        seen["category"] = category
        return {"probability": 0.8, "sigma_names": ["rule-1"], "recommendation": "slow down"}

    result = risk_budget.assess_candidate(
        "dcsync domain credentials", "t1", profile=profile, annotate=_annotate
    )
    assert seen["category"] == "credential"
    assert result["phase"] == "credential"
    assert result["sigma_names"] == ["rule-1"]
    assert result["sensor"] == "defender"


def test_charge_persists_and_go_quiet_is_enforce_only(isolated_store, monkeypatch):
    monkeypatch.setattr(
        risk_budget,
        "_config",
        lambda: {
            "enabled": True,
            "mode": "observe",
            "limit": 1.0,
            "go_quiet": True,
            "cooldown_sec": 120.0,
            "decay_per_min": 0.0,
        },
    )
    charge = risk_budget.charge("t1", 0.9, text="exploit target", profile={"dimensions": {"sensor": "defender"}})
    assert charge["accumulated"] > 0
    assert charge["over_limit"] is True
    assert charge["go_quiet"] is False
    assert risk_budget.current("t1")["charges"] == 1
    assert risk_budget.current("t1")["over_limit"] is True
    assert risk_budget.apply_quiet("nmap -sS 10.0.0.1", "t1") == "nmap -sS 10.0.0.1"
    assert risk_budget.quiet_delay("t1") == 0.0

    monkeypatch.setattr(
        risk_budget,
        "_config",
        lambda: {
            "enabled": True,
            "mode": "enforce",
            "limit": 1.0,
            "go_quiet": True,
            "cooldown_sec": 0.0,
            "decay_per_min": 0.0,
        },
    )
    assert risk_budget.should_go_quiet("t1") is True
    quieter = risk_budget.apply_quiet("nmap -sS 10.0.0.1", "t1")
    assert quieter != "nmap -sS 10.0.0.1" and "-T2" in quieter
    assert risk_budget.quiet_delay("t1") > 0.0
    assert risk_budget.quiet_governor("t1") is not None
    assert risk_budget.report("t1")["task"]["over_limit"] is True
    assert risk_budget.reset("t1") is True
    assert risk_budget.current("t1")["accumulated"] == 0.0


def test_triage_scheduler_cooldowns_and_quiet_windows():
    scheduler = TriageScheduler(cooldown_sec=60.0)
    now = time.time()
    ready = {"task_id": "a", "difficulty": 0.3, "queued_at": 1.0}
    cooling = {"task_id": "b", "difficulty": 0.0, "last_attempt_at": now - 10.0, "queued_at": 2.0}
    marked = scheduler.mark_attempt(ready, now=now)
    assert scheduler.is_ready(marked, now=now + 1) is False
    assert scheduler.is_ready(marked, now=now + 61) is True
    ordered = scheduler.order([cooling, ready], now=now)
    assert [row["task_id"] for row in ordered] == ["a", "b"]

    quiet_scheduler = TriageScheduler(quiet_windows=("02:00-04:00",))
    midnight = time.mktime((2026, 1, 1, 3, 0, 0, 0, 0, -1))
    noisy = {"task_id": "noisy", "difficulty": 0.0, "noise": "noisy", "queued_at": 1.0}
    quiet = {"task_id": "quiet", "difficulty": 0.4, "noise": "stealthy", "queued_at": 2.0}
    assert quiet_scheduler.quiet_active(midnight) is True
    assert [row["task_id"] for row in quiet_scheduler.order([noisy, quiet], now=midnight)] == ["quiet", "noisy"]
    active = time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))
    assert quiet_scheduler.quiet_active(active) is False
    assert [row["task_id"] for row in quiet_scheduler.order([noisy, quiet], now=active)] == ["noisy", "quiet"]
