"""Audited manual execution registration feeds FactStore provenance."""

from __future__ import annotations

from skills.lazyown_facts import Config, FactStore


def _cfg(root):
    sessions = root / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    return Config(
        base_dir=root,
        sessions_dir=sessions,
        facts_file=sessions / "policy_facts.json",
        xml_glob="scan_*.nmap.xml",
        txt_glob="*.txt",
        log_level="WARNING",
        require_provenance=True,
    )


def _xml(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<?xml version="1.0"?><nmaprun><host><address addr="10.0.0.5" addrtype="ipv4"/>'
        '<ports><port protocol="tcp" portid="445"><state state="open"/>'
        '<service name="microsoft-ds" product="Samba" version="4.0"/></port></ports>'
        "</host></nmaprun>",
        encoding="utf-8",
    )
    return path


def test_manual_registration_admits_factstore_parse(tmp_path):
    from cli.commands.lazy_scan import register_manual
    from modules import execution_integrity

    cfg = _cfg(tmp_path)
    xml = _xml(cfg.sessions_dir / "scan_10.0.0.5.nmap.xml")
    assert FactStore(cfg).ingest_xml(xml) == 0
    result = register_manual(
        f'register {xml} --target 10.0.0.5 --note "operator ran nmap by hand"', sessions_dir=str(cfg.sessions_dir)
    )
    assert result["ok"] is True and result["execution_id"]
    record = execution_integrity.recent_executions(limit=1, sessions_dir=cfg.sessions_dir)[0]
    assert record["source"] == "manual"
    assert record["ok"] is True
    assert record["metadata"]["manual"] is True and record["metadata"]["attested"] is True
    assert "operator ran nmap by hand" in record["metadata"]["note"]
    assert record["artifacts"][0]["path"] == str(xml.resolve())
    store = FactStore(cfg)
    assert store.ingest_xml(xml) == 1
    assert store.facts_for("10.0.0.5").services[0].port == 445


def test_trust_manual_alias_and_rejection_outside_sessions(tmp_path):
    from cli.commands.lazy_scan import register_manual
    from modules import execution_integrity

    cfg = _cfg(tmp_path)
    xml = _xml(cfg.sessions_dir / "scan_10.0.0.6.nmap.xml")
    alias = register_manual(f"--trust-manual {xml}", sessions_dir=str(cfg.sessions_dir))
    assert alias["ok"] is True
    assert execution_integrity.artifact_provenance(xml, sessions_dir=cfg.sessions_dir) is not None

    outside = _xml(tmp_path / "outside.xml")
    rejected = register_manual(f"register {outside}", sessions_dir=str(cfg.sessions_dir))
    assert rejected["ok"] is False and "rejected" in rejected["detail"]
    assert register_manual("register")["ok"] is False
    assert register_manual("nonsense /tmp/x")["ok"] is False
