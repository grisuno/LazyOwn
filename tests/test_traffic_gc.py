"""Evidence GC bb22s referenced and cc33ly written snapshots."""

from __future__ import annotations

import os
import time

from modules.evidence_store import EvidenceStore


def _age(path, seconds: float) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_gc_removes_unreferenced_old_snapshot(tmp_path):
    store = EvidenceStore("t1", base_dir=tmp_path)
    store.preserve({"digest": "aa11", "output": "x"})
    store.preserve({"digest": "bb22", "output": "y"})
    _age(store.directory / "aa11.json", 120)
    removed = store.gc({"bb22"}, grace_seconds=60)
    assert removed == 1
    assert store.fetch("aa11") is None
    assert store.fetch("bb22") is not None


def test_gc_never_removes_cc33_snapshot(tmp_path):
    store = EvidenceStore("t1", base_dir=tmp_path)
    store.preserve({"digest": "cc33", "output": "x"})
    assert store.gc(set(), grace_seconds=3600) == 0
    assert store.fetch("cc33") is not None
