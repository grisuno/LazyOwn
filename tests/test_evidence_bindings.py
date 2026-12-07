"""Evidence snapshots survive traffic rotation and re-bind idempotently."""

from __future__ import annotations

from modules.evidence_store import EvidenceStore


def test_preserve_fetch_and_has(tmp_path):
    store = EvidenceStore("t1", base_dir=tmp_path)
    digest = store.preserve({"digest": "ab12", "command": "curl", "output": "200 OK"})
    assert digest == "ab12"
    assert store.has("ab12") is True
    snapshot = store.fetch("ab12")
    assert snapshot["command"] == "curl"
    assert snapshot["output"] == "200 OK"


def test_rebinding_same_digest_does_not_rewrite(tmp_path):
    store = EvidenceStore("t1", base_dir=tmp_path)
    store.preserve({"digest": "ab12", "output": "first"})
    path = store.directory / "ab12.json"
    first_mtime = path.stat().st_mtime_ns
    store.preserve({"digest": "ab12", "output": "second"})
    assert path.stat().st_mtime_ns == first_mtime
    assert store.fetch("ab12")["output"] == "first"


def test_unsafe_digest_is_rejected(tmp_path):
    store = EvidenceStore("t1", base_dir=tmp_path)
    assert store.preserve({"digest": "../../etc/passwd"}) == ""
