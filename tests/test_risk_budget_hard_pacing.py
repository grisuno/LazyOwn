"""Hard campaign detection budget and per-phase dwell/cooldown pacing."""

from __future__ import annotations

from modules.loop import paths, risk_budget


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)


def _config(mode="enforce", limit=1.0, go_quiet=True):
    return {
        "enabled": True,
        "mode": mode,
        "limit": limit,
        "go_quiet": go_quiet,
        "cooldown_sec": 120.0,
        "decay_per_min": 0.0,
        "phase_cooldowns": {"credential": 8.0, "exploit": 5.0},
        "phase_dwell": {"credential": 4.0, "exploit": 3.0},
    }


def test_hard_budget_blocks_dispatch_only_under_enforce(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    cfg = _config()
    monkeypatch.setattr(risk_budget, "_config", lambda: cfg)
    assert risk_budget.blocks_dispatch("t1") is False
    risk_budget.charge("t1", 0.9, text="dump lsass credentials", profile={"dimensions": {"sensor": "defender"}})
    assert risk_budget.current("t1")["over_limit"] is True
    assert risk_budget.blocks_dispatch("t1") is True
    observe = _config(mode="observe")
    assert risk_budget.blocks_dispatch("t1", config=observe) is False
    high_limit = _config(limit=99.0)
    assert risk_budget.blocks_dispatch("t1", config=high_limit) is False


def test_phase_cooldown_and_dwell_when_risk_accumulates(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    cfg = _config(limit=99.0, go_quiet=False)
    monkeypatch.setattr(risk_budget, "_config", lambda: cfg)
    risk_budget.charge("t1", 0.05, text="dump credentials", profile={"dimensions": {"sensor": "defender"}}, now=1000.0)
    pacing = risk_budget.phase_pacing("t1", "credential", now=1001.0)
    assert pacing["phase"] == "credential"
    assert pacing["cooldown_sec"] == 8.0
    assert 0.0 < pacing["cooldown_remaining_sec"] <= 8.0
    assert pacing["wait_sec"] == pacing["cooldown_remaining_sec"]
    assert pacing["action"] == "cooldown"
    later = risk_budget.phase_pacing("t1", "credential", now=1100.0)
    assert later["cooldown_remaining_sec"] == 0.0 and later["wait_sec"] == 0.0

    cfg = _config(limit=0.1, go_quiet=True)
    risk_budget.charge("t1", 0.9, text="dump credentials", profile={"dimensions": {"sensor": "defender"}}, now=1199.0)
    quiet = risk_budget.phase_pacing("t1", "credential", now=1200.0)
    assert quiet["over_limit"] is True and quiet["go_quiet"] is True
    assert quiet["action"] == "go_quiet"
    assert quiet["dwell_sec"] == 8.0
    assert quiet["wait_sec"] >= 8.0
