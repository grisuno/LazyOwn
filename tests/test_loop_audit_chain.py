"""Loop and beacon audit timelines are tamper-evident hash chains."""

from __future__ import annotations

from modules.loop_audit import LoopAudit


def test_loop_audit_chain_links_and_detects_tamper(tmp_path):
    audit = LoopAudit("chain1", path=tmp_path / "audit_chain1.jsonl")
    first = audit.record("run_start", goal="own")
    second = audit.record_command("nmap 10.0.0.5", "ok", 0.1)
    assert first["prev_hash"] == "0" * 64
    assert second["prev_hash"] == first["hash"]
    assert audit.verify_chain() is True
    lines = audit.path.read_text(encoding="utf-8").splitlines()
    lines[0] = lines[0].replace('"own"', '"tampered"')
    audit.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert audit.verify_chain() is False
