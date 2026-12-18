"""Loop skill packs: registry, toggles, run scope and selector proposals."""

from __future__ import annotations

import pytest

from modules.loop import skills as loop_skills
from modules.selection.skill_pack import SkillPackSelector


@pytest.fixture()
def payload_store(monkeypatch):
    store = {"payload": {"rhost": "127.0.0.1"}}

    def _load(target=None):
        return dict(store["payload"])

    def _save(data, target=None):
        store["payload"] = dict(data)

    import core.config

    monkeypatch.setattr(core.config, "load_payload", _load)
    monkeypatch.setattr(core.config, "save_payload", _save)
    import modules.orchestrator_config as config

    config.reload()
    yield store
    config.reload()


def test_skill_order_and_metadata_match_confirmed_improvement_order():
    assert loop_skills.skill_ids() == (
        "web",
        "credentials",
        "pivot",
        "postexp",
        "ad",
        "beacon",
        "labs",
        "research",
    )
    catalogue = loop_skills.catalogue()
    assert [row["skill_id"] for row in catalogue["skills"]] == list(loop_skills.skill_ids())
    assert catalogue["order"] == list(loop_skills.skill_ids())
    assert catalogue["enabled"] == ["web", "credentials", "pivot", "postexp", "ad", "beacon", "research"]
    labs = loop_skills.get_skill("labs")
    assert labs is not None and labs.requires_lab and labs.autonomous
    research = loop_skills.get_skill("research")
    assert research is not None and research.autonomous is False
    for row in catalogue["skills"]:
        assert row["surface"]["cli"] == "lazy_skill packs"
        assert row["surface"]["flask"] == "/loop/skills"
        assert row["surface"]["api"] == "/api/loop/skills"


def test_skill_toggle_persists_to_payload_and_filters_enabled(payload_store):
    summary = loop_skills.set_enabled("web", False)
    assert summary["skill"] == "web"
    assert summary["disabled"] == ["web"]
    assert payload_store["payload"]["orchestrator"]["skills"]["disabled"] == ["web"]
    assert "web" not in loop_skills.enabled_skill_ids()
    assert loop_skills.set_enabled("web", True)["disabled"] == []
    with pytest.raises(KeyError):
        loop_skills.set_enabled("nope", True)


def test_run_scope_overrides_skills_and_lab_context(payload_store):
    assert loop_skills.lab_context_active() is False
    with loop_skills.run_scope(skills=("web",), lab="gym_ad_lab_chain", experiment="exp-1") as current:
        assert current == {"skills": ["web"], "lab": "gym_ad_lab_chain", "experiment": "exp-1"}
        assert loop_skills.enabled_skill_ids() == ["web"]
        assert loop_skills.lab_context_active() is True
        assert loop_skills.catalogue()["enabled"] == ["web"]
        assert loop_skills.run_context()["experiment"] == "exp-1"
    assert loop_skills.enabled_skill_ids() == [
        "web",
        "credentials",
        "pivot",
        "postexp",
        "ad",
        "beacon",
        "research",
    ]
    assert loop_skills.run_context()["experiment"] == ""


def test_lab_context_reads_payload_lab_gym_and_orchestrator_section(payload_store):
    payload_store["payload"]["lab"] = "gym_ad_lab_chain"
    assert loop_skills.lab_context_active() is True
    payload_store["payload"] = {"orchestrator": {"lab": "metasploitable"}}
    assert loop_skills.lab_context_active() is True
    assert "labs" in loop_skills.enabled_skill_ids()
    assert loop_skills.lab_context_active(lab="explicit") is True


def _bind_rows(monkeypatch, rows):
    monkeypatch.setattr("modules.chain_registry.scan_all", lambda *a, **k: list(rows))
    import modules.chain_match as chain_match

    chain_match.reset_cache()


_WEB_ROWS = [
    {"name": "apt_web_panda", "enabled": True, "valid": True, "tags": ["web", "http"], "platforms": ["linux"]},
    {"name": "apt_web_kitten", "enabled": True, "valid": True, "tags": ["web", "http"], "platforms": ["linux"]},
    {"name": "ctf_creds_spray", "enabled": True, "valid": True, "tags": ["ssh", "credentials"], "platforms": []},
    {"name": "apt_lateral_movement", "enabled": True, "valid": True, "tags": ["lateral", "pivot"], "platforms": []},
    {"name": "gym_ad_lab_chain", "enabled": True, "valid": True, "tags": ["gym", "ad-lab"], "platforms": ["linux"]},
    {"name": "apt_disabled", "enabled": False, "valid": True, "tags": ["web", "http"], "platforms": ["linux"]},
    {"name": "apt_windows_only", "enabled": True, "valid": True, "tags": ["web", "http"], "platforms": ["windows"]},
]


def test_skill_pack_selector_proposes_first_enabled_matching_chain(monkeypatch, payload_store):
    from modules.selection.base import SelectionContext

    _bind_rows(monkeypatch, _WEB_ROWS)
    selector = SkillPackSelector()
    ctx = SelectionContext(target="10.0.0.5", phase="exploit", os_hint="linux", services=("http",))
    decision = selector.propose(ctx)
    assert decision is not None
    assert decision.command == "apt_chain apt_web_panda 10.0.0.5"
    assert decision.source == "skill:web"
    assert "skill pack web" in decision.reason
    assert decision.priority == 4


def test_skill_pack_selector_respects_exclude_toggles_and_phase(monkeypatch, payload_store):
    from modules.selection.base import SelectionContext

    _bind_rows(monkeypatch, _WEB_ROWS)
    selector = SkillPackSelector()
    excluded = frozenset({"apt_chain apt_web_panda 10.0.0.5"})
    ctx = SelectionContext(
        target="10.0.0.5", phase="exploit", os_hint="linux", services=("http",), exclude=excluded
    )
    assert selector.propose(ctx).command == "apt_chain apt_web_kitten 10.0.0.5"
    loop_skills.set_enabled("web", False)
    assert selector.propose(ctx) is None
    loop_skills.set_enabled("web", True)
    wrong_phase = SelectionContext(target="10.0.0.5", phase="cred", os_hint="linux", services=("http",))
    assert selector.propose(wrong_phase) is None


def test_skill_pack_selector_requires_creds_except_lateral(monkeypatch, payload_store):
    from modules.selection.base import SelectionContext

    _bind_rows(monkeypatch, _WEB_ROWS)
    selector = SkillPackSelector()
    without_creds = SelectionContext(
        target="10.0.0.5", phase="exploit", services=(), extra={"goal": "pivot tunnel internally"}
    )
    assert selector.propose(without_creds) is None
    with_creds = SelectionContext(
        target="10.0.0.5", phase="exploit", has_creds=True, extra={"goal": "pivot tunnel internally"}
    )
    decision = selector.propose(with_creds)
    assert decision is not None and decision.command == "apt_chain apt_lateral_movement 10.0.0.5"
    assert decision.source == "skill:pivot"
    lateral = SelectionContext(
        target="10.0.0.5", phase="lateral", has_creds=False, extra={"goal": "pivot laterally"}
    )
    assert selector.propose(lateral) is not None


def test_skill_pack_selector_lab_pack_needs_lab_context(monkeypatch, payload_store):
    from modules.selection.base import SelectionContext

    _bind_rows(monkeypatch, _WEB_ROWS)
    selector = SkillPackSelector()
    outside = SelectionContext(target="10.0.0.5", phase="enum", extra={"goal": "practice lab"})
    assert selector.propose(outside) is None
    inside = SelectionContext(target="10.0.0.5", phase="enum", extra={"goal": "practice lab", "lab": "gym_ad_lab_chain"})
    decision = selector.propose(inside)
    assert decision is not None
    assert decision.command == "apt_chain gym_ad_lab_chain 10.0.0.5"
    assert decision.source == "skill:labs"


def test_skill_pack_selector_never_proposes_guidance_only_research(monkeypatch, payload_store):
    from modules.selection.base import SelectionContext

    _bind_rows(monkeypatch, _WEB_ROWS)
    selector = SkillPackSelector()
    ctx = SelectionContext(target="10.0.0.5", phase="exploit", extra={"goal": "research experiment compare"})
    assert selector.propose(ctx) is None


def test_skill_pack_is_registered_in_shared_cascade():
    from modules.selection.registry import all_selectors

    names = [selector.name for selector in all_selectors()]
    assert "skill_pack" in names
