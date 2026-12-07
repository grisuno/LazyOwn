"""Trigger watermark and merge policy tests."""

from __future__ import annotations

from modules import loop_triggers


def test_hint_fingerprint_is_stable_and_version_sensitive():
    row = {"cve": "CVE-2026-1", "product": "Apache Tomcat", "version": "9.0.1", "host": "10.0.0.5", "port": 8080}
    first = loop_triggers.hint_fingerprint(row)
    assert first == loop_triggers.hint_fingerprint(dict(row))
    changed = dict(row, version="9.0.2")
    assert loop_triggers.hint_fingerprint(changed) != first


def test_prune_hint_fingerprints_drops_stale_and_bad_rows():
    store = {"fresh": 100.0, "stale": 1.0, "bad": "x"}
    pruned = loop_triggers.prune_hint_fingerprints(store, now=110.0, ttl=20.0)
    assert pruned == {"fresh": 100.0}
