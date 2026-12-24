"""Permission audit log entries are hash-chained for tamper detection."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SKILLS = Path(__file__).resolve().parent.parent / "skills"
if str(SKILLS) not in sys.path:
    sys.path.insert(0, str(SKILLS))


def test_permissions_audit_chain_verifies_and_detects_tampering(tmp_path):
    from lazyown_permissions import PermissionSystem

    system = PermissionSystem(tmp_path)
    system.evaluate("lazyown_get_config", {})
    system.evaluate("lazyown_run_command", {"command": "ls"})
    assert system.verify_audit_chain() is True
    lines = system.audit_log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    second = json.loads(lines[1])
    assert second["prev_hash"] == first["hash"]
    lines[0] = json.dumps({**first, "reason": "tampered"})
    system.audit_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert system.verify_audit_chain() is False
