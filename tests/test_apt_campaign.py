"""Tests for APT campaign orchestration (persona fan-out, manifest, parallel run)."""

from __future__ import annotations

import json
import threading
import time

import pytest

from modules import apt_campaign


@pytest.fixture()
def store_dir(tmp_path, monkeypatch):
    """Point the loop store and campaign artifacts at a temporary directory."""
    import modules.loop.paths as loop_paths
    from modules import apt_feedback

    campaigns = tmp_path / "campaigns"
    campaigns.mkdir(exist_ok=True)
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(apt_campaign, "CAMPAIGNS_DIR", campaigns)
    monkeypatch.setattr(apt_feedback, "_feedback_dir", lambda: campaigns)
    yield tmp_path


def test_resolve_personas_returns_all_ten():
    personas = apt_campaign.resolve_personas(None)
    assert len(personas) == 10
    names = {p["persona"] for p in personas}
    assert "APT28" in names
    assert "APT32" in names
    assert "FIN7" in names
    assert "Turla" in names
    assert "Rocke" in names
    assert "VoltTyphoon" in names


def test_resolve_personas_subset_by_canonical():
    personas = apt_campaign.resolve_personas(["APT28", "APT29"])
    assert len(personas) == 2
    assert {p["persona"] for p in personas} == {"APT28", "APT29"}


def test_resolve_personas_alias_resolves():
    personas = apt_campaign.resolve_personas(["oceanlotus"])
    assert len(personas) == 1
    assert personas[0]["persona"] == "APT32"


def test_resolve_personas_deduplicates():
    personas = apt_campaign.resolve_personas(["APT28", "APT28", "APT28"])
    assert len(personas) == 1


def test_resolve_personas_unknown_raises():
    with pytest.raises(ValueError):
        apt_campaign.resolve_personas(["not-a-persona"])


def test_resolve_personas_explicit_persona_key():
    personas = apt_campaign.resolve_personas(["APT28"])
    assert all("persona" in p for p in personas)
    assert all(p["persona"] for p in personas)


def test_create_persona_tasks_sets_fields(store_dir):
    personas = apt_campaign.resolve_personas(["APT28", "FIN7"])
    entries = apt_campaign.create_persona_tasks("sweep range", "10.20.0.5", personas)
    assert len(entries) == 2
    for entry in entries:
        assert entry["task_id"]
        assert entry["persona"] in ("APT28", "FIN7")
        assert entry["playbook"]
        assert entry["noise_tier"] in ("stealthy", "moderate", "noisy")


def test_campaign_manifest_digests():
    entries = [{"persona": "APT28", "task_id": "t0001", "playbook": "apt28", "noise_tier": "moderate", "platforms": ["windows"]}]
    manifest = apt_campaign.campaign_manifest("sweep range", "10.20.0.5", entries, swarm=True, rounds=3, workers=2)
    assert manifest["goal"] == "sweep range"
    assert manifest["target"] == "10.20.0.5"
    assert manifest["swarm"] is True
    assert manifest["rounds"] == 3
    assert manifest["workers"] == 2
    assert manifest["goal_digest"]
    assert manifest["scope_digest"]
    assert manifest["campaign_id"].startswith("camp_")
    assert len(manifest["entries"]) == 1


def test_write_manifest_persists(tmp_path):
    entries = [{"persona": "APT28", "task_id": "t0001", "playbook": "apt28"}]
    manifest = apt_campaign.campaign_manifest("g", "t", entries)
    path = apt_campaign.write_manifest(manifest, out_dir=tmp_path)
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["campaign_id"] == manifest["campaign_id"]
    assert data["entries"][0]["persona"] == "APT28"


def test_run_campaign_dry_run(store_dir):
    entries = apt_campaign.create_persona_tasks("g", "t", apt_campaign.resolve_personas(["APT28"]))
    result = apt_campaign.run_campaign(
        shell=None,
        params={},
        entries=entries,
        goal="g",
        target="t",
        concurrency=2,
        dry_run=True,
    )
    assert result["mode"] == "dry-run"
    assert result["entries"] == entries
    assert result["manifest"]


def test_run_campaign_parallel_runs_each_persona(store_dir, monkeypatch):
    import modules.lazy_runner as lazy_runner

    entries = apt_campaign.create_persona_tasks("g", "t", apt_campaign.resolve_personas(["APT28", "FIN7"]))
    calls = []

    def fake_run_loop(shell, params, config):
        calls.append(config.task_id)
        return {"task_id": config.task_id, "persona": "", "rounds": 1}

    monkeypatch.setattr(lazy_runner, "run_loop", fake_run_loop)
    result = apt_campaign.run_campaign(
        shell=None,
        params={},
        entries=entries,
        goal="g",
        target="t",
        concurrency=2,
    )
    assert result["mode"] == "apt-campaign"
    assert result["personas"] == 2
    assert result["ok"] == 2
    assert result["failed"] == 0
    assert len(calls) == 2
    assert result["results"]


def test_run_campaign_respects_concurrency(store_dir, monkeypatch):
    import modules.lazy_runner as lazy_runner

    entries = apt_campaign.create_persona_tasks("g", "t", apt_campaign.resolve_personas(["APT28", "FIN7", "Turla"]))
    active = {"count": 0, "max": 0}
    lock = threading.Lock()

    def fake_run_loop(shell, params, config):
        with lock:
            active["count"] += 1
            active["max"] = max(active["max"], active["count"])
        time.sleep(0.05)
        with lock:
            active["count"] -= 1
        return {"task_id": config.task_id}

    monkeypatch.setattr(lazy_runner, "run_loop", fake_run_loop)
    apt_campaign.run_campaign(shell=None, params={}, entries=entries, goal="g", target="t", concurrency=2)
    assert active["max"] <= 2


def test_run_campaign_reports_errors(store_dir, monkeypatch):
    import modules.lazy_runner as lazy_runner

    entries = apt_campaign.create_persona_tasks("g", "t", apt_campaign.resolve_personas(["APT28", "FIN7"]))

    def fake_run_loop(shell, params, config):
        if config.task_id == entries[0]["task_id"]:
            raise RuntimeError("boom")
        return {"task_id": config.task_id}

    monkeypatch.setattr(lazy_runner, "run_loop", fake_run_loop)
    result = apt_campaign.run_campaign(shell=None, params={}, entries=entries, goal="g", target="t")
    assert result["ok"] == 1
    assert result["failed"] == 1
    assert "error" in result["results"][entries[0]["persona"]]
