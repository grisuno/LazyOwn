"""Addon migration ratchet: convertible remaining count may only decrease."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "addon_migration_audit.py"


def _module():
    spec = importlib.util.spec_from_file_location("addon_migration_audit_ratchet", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_ratchet_never_raises_floor(tmp_path):
    mod = _module()
    ledger = {"counts": {"thin_wrapper": 1}, "commands": [{"command": "not_migrated_xyz", "lossless_replace": True}]}
    path = tmp_path / "ratchet.json"
    floor = mod.update_ratchet(ledger, path)
    assert floor["convertible_remaining"] == 1
    mirrored = {
        **ledger,
        "counts": {"thin_wrapper": 2},
        "commands": ledger["commands"] + [{"command": "another_unmigrated", "lossless_replace": True}],
    }
    ok, measured, stored = mod.check_ratchet(mirrored, path)
    assert measured["convertible_remaining"] == 2 and not ok
    lowered = mod.update_ratchet(mirrored, path)
    assert lowered == stored
