"""Campaign credit-assignment telemetry and shrinkage ranking contracts."""

from __future__ import annotations

import pytest

from modules.loop import credit, credit_model, paths


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    return tmp_path


class _FakeModel:
    def __init__(self, states):
        self._states = states

    def snapshot(self):
        return {"phase": "impact", "hosts": self._states}


def test_shrinkage_and_model_fit_prioritises_high_delta_family():
    rows = [
        {"delta_rank": 2, "features": {"action_family": "exploit", "phase": "impact"}},
        {"delta_rank": 3, "features": {"action_family": "exploit", "phase": "impact"}},
        {"delta_rank": 4, "features": {"action_family": "exploit", "phase": "impact"}},
        {"delta_rank": 0, "features": {"action_family": "recon", "phase": "impact"}},
    ]
    model = credit_model.fit(rows)
    assert model["samples"] == 4
    good = credit_model.predict_delta(model, {"action_family": "exploit", "phase": "impact"})
    bad = credit_model.predict_delta(model, {"action_family": "recon", "phase": "impact"})
    assert good["delta"] > bad["delta"]
    assert credit_model.adjustment_from_delta(good["delta"], samples=good["samples"]) > 0
    assert credit_model.adjustment_from_delta(good["delta"], samples=1) == 0.0


def test_begin_and_finish_intent_records_rank_delta_and_redacts_persist(isolated_store):
    before = _FakeModel({"10.0.0.1": {"state": "exploited"}})
    after = _FakeModel({"10.0.0.1": {"state": "owned"}, "10.0.0.2": {"state": "exploited"}})
    context = credit.begin_intent("task-1", 7, "exfiltrate config from 10.0.0.1", model=before)
    assert context["before_rank"] == 3
    row = credit.finish_intent(
        context,
        outcome={"state": "done", "findings": 1},
        transcripts=[("id", "uid=0(root)")],
        model=after,
    )
    assert row is not None
    assert row["delta_rank"] == (4 + 3) - 3
    assert row["task_id"] == "task-1"
    assert credit.credit_path().is_file()
    assert credit.credit_path().stat().st_mode & 0o777 == 0o600
    reconciliation = credit.reconcile_task("task-1")
    assert reconciliation["intents"] == 1
    assert reconciliation["total_delta_rank"] == 4


def test_rank_candidates_observe_returns_empty_and_enforce_requires_samples(isolated_store, monkeypatch):
    monkeypatch.setattr(
        credit,
        "_config",
        lambda: {"enabled": True, "mode": "observe", "min_samples": 50, "prior_weight": 5.0},
    )
    assert credit.rank_candidates(["exploit host"], snapshot={"hosts": {}}) == {}
    monkeypatch.setattr(
        credit,
        "_config",
        lambda: {"enabled": True, "mode": "enforce", "min_samples": 1, "prior_weight": 5.0},
    )
    rows = [
        {"delta_rank": 2, "features": {"action_family": "unknown", "phase": "unknown"}}
        for _ in range(4)
    ]
    for row in rows:
        credit._config()  # settings already patched
    model = credit_model.fit(rows)
    monkeypatch.setattr(credit, "load_model", lambda: model)
    monkeypatch.setattr(
        credit,
        "intent_features",
        lambda text, snap=None: {"action_family": "unknown", "phase": "unknown"},
    )
    ranked = credit.rank_candidates(["probe host"], snapshot={"hosts": {}})
    assert ranked and ranked["probe host"] > 0


def test_report_and_export(isolated_store):
    context = credit.begin_intent("task-2", 1, "recon", model=_FakeModel({}))
    credit.finish_intent(context, model=_FakeModel({"10.0.0.1": {"state": "scanned"}}), persist=True)
    report = credit.report()
    assert report["rows"] >= 1
    assert "model" in report
    export_path = isolated_store / "export.jsonl"
    assert credit.export_rows(export_path) == str(export_path)
    assert export_path.read_text(encoding="utf-8").strip()
