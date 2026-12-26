"""Execution-integrity ledger and fact provenance guard contracts."""

from __future__ import annotations

import json
from pathlib import Path

from modules import execution_integrity
from modules.world_model import WorldModel
from skills.lazyown_facts import Config, FactStore

XML = """<?xml version="1.0"?>
<nmaprun><host><address addr="10.0.0.5" addrtype="ipv4"/><ports>
<port protocol="tcp" portid="445"><state state="open"/>
<service name="microsoft-ds" product="Samba" version="4.15"/></port>
</ports></host></nmaprun>
"""


def _cfg(sessions: Path, *, require: bool = True) -> Config:
    sessions.mkdir(parents=True, exist_ok=True)
    return Config(
        base_dir=sessions.parent,
        sessions_dir=sessions,
        facts_file=sessions / "policy_facts.json",
        xml_glob="scan_*.nmap.xml",
        txt_glob="*.txt",
        log_level="CRITICAL",
        require_provenance=require,
    )


def test_record_execution_binds_artifact_hash_and_detects_tamper(tmp_path: Path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    artifact = sessions / "scan_10.0.0.5.nmap.xml"
    artifact.write_text(XML, encoding="utf-8")
    before = execution_integrity.artifact_provenance(artifact, sessions_dir=sessions)
    assert before is None

    record = execution_integrity.record_execution(
        "lazynmap 10.0.0.5 -oX sessions/scan_10.0.0.5.nmap.xml",
        tool="worker_shell",
        source="loop",
        ok=True,
        output="starting nmap",
        sessions_dir=sessions,
        target="10.0.0.5",
    )
    assert record is not None
    assert record["artifacts"][0]["path"] == str(artifact.resolve())
    proof = execution_integrity.artifact_provenance(artifact, sessions_dir=sessions)
    assert proof is not None and proof["ok"] is True

    artifact.write_text(XML.replace("Samba", "Tampered"), encoding="utf-8")
    assert execution_integrity.artifact_provenance(artifact, sessions_dir=sessions) is None


def test_failed_execution_never_grants_provenance(tmp_path: Path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    artifact = sessions / "scan_10.0.0.5.nmap.xml"
    artifact.write_text(XML, encoding="utf-8")
    execution_integrity.record_execution(
        "lazynmap 10.0.0.5",
        ok=False,
        exit_code=1,
        output="failed",
        artifacts=[artifact],
        sessions_dir=sessions,
    )
    assert execution_integrity.artifact_provenance(artifact, sessions_dir=sessions) is None


def test_factstore_enforces_provenance_for_parse_save_reload(tmp_path: Path):
    sessions = tmp_path / "sessions"
    cfg = _cfg(sessions)
    artifact = sessions / "scan_10.0.0.5.nmap.xml"
    artifact.write_text(XML, encoding="utf-8")

    unverified = FactStore(cfg)
    assert unverified.ingest_xml(artifact) == 0
    assert unverified.get_host("10.0.0.5") is None
    assert unverified._rejected

    execution_integrity.record_execution(
        "lazynmap 10.0.0.5 -oX sessions/scan_10.0.0.5.nmap.xml",
        ok=True,
        output="ok",
        sessions_dir=sessions,
    )
    verified = FactStore(cfg)
    assert verified.ingest_xml(artifact) == 1
    assert verified.get_host("10.0.0.5").services[0].service == "microsoft-ds"
    verified.save()
    ok, reason = execution_integrity.verify_fact_store(cfg.facts_file, sessions_dir=sessions)
    assert ok is True and reason == ""

    reloaded = FactStore(cfg)
    assert reloaded.get_host("10.0.0.5") is not None

    payload = json.loads(cfg.facts_file.read_text(encoding="utf-8"))
    payload["10.0.0.5"]["services"][0]["version"] = "forged"
    cfg.facts_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tampered = FactStore(cfg)
    assert tampered.get_host("10.0.0.5") is None
    assert any("changed after provenance" in item for item in tampered._rejected)


def test_world_model_consume_requires_verified_fact_store(tmp_path: Path):
    sessions = tmp_path / "sessions"
    cfg = _cfg(sessions)
    artifact = sessions / "scan_10.0.0.5.nmap.xml"
    artifact.write_text(XML, encoding="utf-8")
    execution_integrity.record_execution(
        "nmap -oX sessions/scan_10.0.0.5.nmap.xml 10.0.0.5",
        ok=True,
        output="open 445/tcp",
        sessions_dir=sessions,
    )
    store = FactStore(cfg)
    assert store.ingest_xml(artifact) == 1
    store.save()

    unverified = tmp_path / "unverified_facts.json"
    unverified.write_text(cfg.facts_file.read_text(encoding="utf-8"), encoding="utf-8")
    blocked_world = WorldModel(tmp_path / "world_a.json")
    assert blocked_world.consume_policy_facts(unverified, require_provenance=True) == 0

    allowed_world = WorldModel(tmp_path / "world_b.json")
    assert allowed_world.consume_policy_facts(cfg.facts_file, require_provenance=True) > 0
    assert allowed_world.get_host("10.0.0.5") is not None


def test_config_default_requires_provenance():
    assert Config.default().require_provenance is True
