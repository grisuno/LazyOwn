"""Scenario priors reach the planner via passive_signals after apt_distil cleanup."""

from __future__ import annotations

from modules.apt_distil import prompt as apt_prompt
from modules.apt_distil import store
from modules.loop import passive_signals


def test_scenario_prior_block_bridges_apt_distil(tmp_path, monkeypatch):
    db = tmp_path / "experience.db"
    monkeypatch.setenv(store.ENV_DB, str(db))
    monkeypatch.setattr(
        apt_prompt,
        "_task_context",
        lambda task_id, **kwargs: ({"scenario_key": "gym:ms2:web"}, {}),
    )
    store.record_attempt(
        {
            "task_id": "t1",
            "scenario_key": "gym:ms2:web",
            "action_kind": "verb",
            "action_id": "gobuster -u {host}",
            "outcome": "success",
            "success": True,
            "evidence_digest": "ev1",
        }
    )
    store.record_attempt(
        {
            "task_id": "t2",
            "scenario_key": "gym:ms2:web",
            "action_kind": "verb",
            "action_id": "full-port-sweep",
            "outcome": "failure",
            "success": False,
            "detected": True,
            "evidence_digest": "ev2",
        }
    )
    block = passive_signals.scenario_prior_block("t1")
    assert "Apt-distil scenario priors" in block
    assert "proven gobuster -u {host}" in block
    assert "avoid full-port-sweep" in block
    assert "<UNTRUSTED_DATA" in block


def test_scenario_prior_block_empty_without_history(tmp_path, monkeypatch):
    monkeypatch.setenv(store.ENV_DB, str(tmp_path / "empty.db"))
    monkeypatch.setattr(apt_prompt, "_task_context", lambda task_id, **kwargs: ({"scenario_key": "gym:none"}, {}))
    assert passive_signals.scenario_prior_block("t1") == ""
