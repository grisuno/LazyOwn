"""Detection-kit contract: defensive rules, MISP import and release bundle."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from detection_kit import build_kit

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "detection_kit"


def test_detection_kit_sources_and_misp_manifest():
    sigma = sorted((KIT / "sigma").glob("*.yml"))
    assert len(sigma) >= 8
    assert len(list((KIT / "yara").glob("*.yar"))) >= 1
    suricata = (KIT / "suricata" / "lazyown.rules").read_text(encoding="utf-8")
    assert suricata.count("sid:") >= 6
    misp = json.loads((KIT / "misp" / "lazyown_surface.json").read_text(encoding="utf-8"))
    assert isinstance(misp, dict) and misp
    event = misp.get("Event", misp)
    assert event.get("info") or event.get("attributes")


def test_build_kit_creates_archive_and_sha256(tmp_path, monkeypatch):
    copied = tmp_path / "detection_kit"
    shutil.copytree(KIT, copied, ignore=shutil.ignore_patterns("dist", "__pycache__"))
    monkeypatch.setattr(build_kit, "kit_root", lambda: copied)
    result = build_kit.build("9.9.9")
    archive = Path(result["archive"])
    sidecar = Path(result["sha256"])
    assert archive.is_file()
    assert sidecar.is_file()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert sidecar.read_text(encoding="utf-8").startswith(digest)


def test_detection_kit_generic_agent_family_and_existing_rules_intact():
    import yaml

    sigma_dir = KIT / "sigma"
    existing = sorted(sigma_dir.glob("lazyown_*.yml"))
    assert len(existing) >= 8
    generic = (
        "generic_agent_scan_synack.yml",
        "generic_agent_bruteforce.yml",
        "management_plane_abuse.yml",
    )
    for name in generic:
        path = sigma_dir / name
        assert path.is_file(), name
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert data.get("id") and data.get("title")
        assert isinstance(data.get("detection"), dict)
        assert data.get("logsource")
        assert data.get("falsepositives")
    brute = yaml.safe_load((sigma_dir / "generic_agent_bruteforce.yml").read_text(encoding="utf-8"))
    assert "count()" in brute["detection"]["condition"]
    management = yaml.safe_load((sigma_dir / "management_plane_abuse.yml").read_text(encoding="utf-8"))
    tools = management["detection"]["selection"]["tool|contains"]
    assert {"velociraptor", "wazuh", "sccm", "intune", "osquery"} <= set(tools)
