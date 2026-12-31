"""APT persona registry, late-phase conditioning and noise-tier contracts."""

from __future__ import annotations

from modules import apt_persona
from modules.emulation import apt_personas
from modules.loop import paths


def _enable_persona(monkeypatch, **overrides):
    cfg = {
        "enabled": True,
        "late_phase_only": True,
        "mode": "compact",
        "max_chars": 1400,
        "budget_tokens": 450,
    }
    cfg.update(overrides)
    monkeypatch.setattr(apt_persona, "_config", lambda: cfg)


def test_registry_maps_ten_personas_and_aliases():
    assert apt_personas.resolve_persona("APT28") == "APT28"
    assert apt_personas.resolve_persona("apt29") == "APT29"
    assert apt_personas.resolve_persona("APT41") == "APT41"
    assert apt_personas.resolve_persona("APT44") == "APT44"
    assert apt_personas.resolve_persona("sandworm_team") == "APT44"
    assert apt_personas.resolve_persona("apt_sandworm") == "APT44"
    assert apt_personas.resolve_persona("sandworm") == "APT44"
    assert apt_personas.resolve_persona("LazarusGroup") == "Lazarus"
    assert apt_personas.resolve_persona("APT32") == "APT32"
    assert apt_personas.resolve_persona("oceanlotus") == "APT32"
    assert apt_personas.resolve_persona("ocean buffalo") == "APT32"
    assert apt_personas.resolve_persona("FIN7") == "FIN7"
    assert apt_personas.resolve_persona("carbanak") == "FIN7"
    assert apt_personas.resolve_persona("Turla") == "Turla"
    assert apt_personas.resolve_persona("uroburos") == "Turla"
    assert apt_personas.resolve_persona("Rocke") == "Rocke"
    assert apt_personas.resolve_persona("iron tiger") == "Rocke"
    assert apt_personas.resolve_persona("VoltTyphoon") == "VoltTyphoon"
    assert apt_personas.resolve_persona("volt typhoon") == "VoltTyphoon"
    assert apt_personas.resolve_persona("vanguard panda") == "VoltTyphoon"
    assert apt_personas.resolve_persona("unknown") == ""


def test_load_persona_exposes_phases_techniques_hints_and_atomics():
    data = apt_personas.load_persona("APT44")
    assert data["persona"] == "APT44"
    assert data["playbook_key"] == "sandworm_team"
    assert data["chain"] == "apt_sandworm"
    assert "windows" in data["platforms"]
    assert data["phases"] and data["by_phase"]
    assert "T1003.006" in data["techniques"]
    assert data["detection_hints"]
    assert any(test["atomic_id"] == "T1003.006" for test in data["atomic_tests"])
    assert len(apt_personas.list_personas()) == 10


def test_late_phase_only_keeps_early_phases_persona_neutral(monkeypatch):
    _enable_persona(monkeypatch)
    early = apt_persona.render_persona("APT44", phase="initial_access")
    assert early == ""
    assert apt_persona.prompt_block_for_task("t1", {"persona": "APT44"}, phase="initial_access") == ""
    late = apt_persona.render_persona("APT44", phase="credential_access")
    assert "APT persona: APT44" in late
    assert "T1003.006" in late
    assert "scope_guard" in late


def test_compact_and_doctrinal_modes_are_bounded_from_playbook_data(monkeypatch):
    _enable_persona(monkeypatch, mode="compact", max_chars=900)
    compact = apt_persona.render_persona("APT29", phase="lateral_movement")
    assert len(compact) <= 900
    assert "Late-phase signature TTPs" in compact
    doctrinal = apt_persona.render_persona("APT29", phase="lateral_movement", mode="doctrinal", max_chars=1800)
    assert "Profile:" in doctrinal
    assert "Late-phase techniques:" in doctrinal
    assert len(doctrinal) <= 1800


def test_persona_inactive_by_default_and_activated_by_playbook(monkeypatch):
    monkeypatch.setattr(
        apt_persona,
        "_config",
        lambda: {
            "enabled": False,
            "late_phase_only": True,
            "mode": "compact",
            "max_chars": 1400,
            "budget_tokens": 450,
        },
    )
    assert apt_persona.is_active({}) is False
    assert apt_persona.prompt_block_for_task("t1", {}, phase="credential_access") == ""
    assert apt_persona.is_active({"playbook": "APT44"}) is True
    block = apt_persona.prompt_block_for_task("t1", {"playbook": "APT44"}, phase="credential_access")
    assert "APT persona: APT44" in block


def test_noise_tiers_map_to_opsec_pacing_and_credit_knobs():
    assert apt_personas.noise_tier("APT29") == "stealthy"
    assert apt_personas.noise_tier("APT44") == "noisy"
    assert apt_personas.noise_tier("APT32") == "moderate"
    assert apt_personas.noise_tier("Turla") == "stealthy"
    assert apt_personas.noise_tier("Rocke") == "noisy"
    assert apt_personas.noise_tier("VoltTyphoon") == "stealthy"
    stealthy = apt_persona.noise_knobs("APT29")
    noisy = apt_persona.noise_knobs("APT44")
    assert stealthy["rps_factor"] < noisy["rps_factor"]
    assert stealthy["noise_budget"] < noisy["noise_budget"]
    assert stealthy["credit_adjustment"] > noisy["credit_adjustment"]
    assert apt_persona.noise_tier_context("APT28")["noise_tier"] == "moderate"


def test_goal_and_scope_digests_are_stable_across_personas():
    a = apt_persona.goal_scope_digests("own the domain", ["10.0.0.0/24", "10.0.0.5"])
    b = apt_persona.goal_scope_digests("own the domain", ["10.0.0.5", "10.0.0.0/24"])
    assert a == b
    assert a["goal_digest"] and a["scope_digest"]
    changed = apt_persona.goal_scope_digests("own the domain", ["10.0.0.0/24"])
    assert changed["goal_digest"] == a["goal_digest"]
    assert changed["scope_digest"] != a["scope_digest"]


def test_activate_for_task_sets_persona_record(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    from modules.loop.stores import TaskStore

    store = TaskStore()
    task = store.create("emulate", "desc")
    assert apt_persona.activate_for_task(task.task_id, "sandworm_team") is True
    record = TaskStore().get(task.task_id)
    assert record["apt_persona"] == "APT44"
    assert record["apt_persona_enabled"] is True
