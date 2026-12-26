"""APT44/Sandworm alias resolution, ART enrichment and persona contracts."""

from __future__ import annotations

from modules import apt_persona
from modules.apt_playbooks import AptPlaybookEngine
from modules.emulation import apt_personas


def test_apt44_resolves_through_playbook_engine_keys_and_aliases():
    engine = AptPlaybookEngine()
    for key in ("APT44", "apt44", "sandworm", "sandworm_team", "apt_sandworm", "Sandworm Team"):
        playbook = engine.get(key)
        assert playbook is not None, key
        assert playbook.apt_name == "Sandworm Team"
    assert engine.resolve_key("apt44") == "sandworm_team"


def test_sandworm_playbook_enriched_with_range_relevant_art_techniques():
    engine = AptPlaybookEngine()
    playbook = engine.get("APT44")
    assert playbook is not None
    techniques = {phase.technique_id for phase in playbook.phases}
    for required in (
        "T1003.006",
        "T1003.003",
        "T1021.006",
        "T1021.004",
        "T1489",
        "T1490",
        "T1041",
        "T1071.001",
    ):
        assert required in techniques
    report = engine.validate(playbook)
    found = {row["atomic_id"] for row in report["found"]}
    assert {"T1003.006", "T1021.006", "T1489", "T1490", "T1041", "T1071.001"} <= found


def test_apt44_persona_doctrinal_contains_wipers_and_management_techniques(monkeypatch):
    monkeypatch.setattr(
        apt_persona,
        "_config",
        lambda: {
            "enabled": True,
            "late_phase_only": True,
            "mode": "doctrinal",
            "max_chars": 5000,
            "budget_tokens": 1400,
        },
    )
    block = apt_persona.render_persona("APT44")
    assert "Sandworm Team" in block
    assert "DCSync" in block or "T1003.006" in block
    assert "Stop Service" in block or "T1489" in block
    assert "Inhibit System Recovery" in block or "T1490" in block
    assert apt_persona.prompt_block_for_task("t1", {}, playbook="apt_sandworm", phase="initial_access") == ""


def test_apt44_registry_identity():
    spec = apt_personas.persona_spec("sandworm_team")
    assert spec["persona"] == "APT44"
    assert spec["chain"] == "apt_sandworm"
    assert spec["playbook"] == "sandworm_team"
    assert spec["noise_tier"] == "noisy"
    data = apt_personas.load_persona("APT44")
    assert "T1021.006" in data["techniques"]
    assert any("WinRM" in hint or "DNS" in hint for hint in data["detection_hints"])
