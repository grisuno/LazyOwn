"""Verb index cache, short tokens and enabled-only prompt injection."""

from __future__ import annotations

from modules.loop import verb_index


def test_search_reuses_cached_documents_and_doc_freq(monkeypatch):
    calls: list[int] = []
    original = verb_index._documents

    def _spy(entries=None, manifests=None):
        calls.append(1)
        return original(entries, manifests)

    monkeypatch.setattr(verb_index, "_documents", _spy)
    entries = {
        "secretsdump": {"description": "Dump credentials from target", "phase": "cred", "enabled": True},
        "webprobe": {"description": "Probe web credentials login", "phase": "enum", "enabled": False},
        "rpcdump": {"description": "Enumerate RPC endpoints", "phase": "enum", "enabled": True},
    }
    first = verb_index.search("dump credentials", entries=entries, manifests={}, limit=3)
    assert first and first[0]["verb"] == "secretsdump"
    second = verb_index.search("drop credentials", entries=entries, manifests={}, limit=3)
    assert second and calls == [1]
    enabled = verb_index.search("dump credentials", entries=entries, manifests={}, enabled_only=True, limit=5)
    assert all(row["verb"] != "webprobe" and row["enabled"] for row in enabled)
    assert calls == [1]
    entries["webprobe"]["enabled"] = True
    verb_index.search("probe web credentials", entries=entries, manifests={}, enabled_only=True, limit=5)
    assert calls == [1, 1]


def test_short_tokens_are_kept():
    tokens = verb_index._tokens("ad da c2 nmap the from")
    for expected in ("ad", "da", "c2", "nmap"):
        assert expected in tokens
    assert "the" not in tokens and "from" not in tokens
    entries = {"ad_enum": {"description": "enumerate ad da", "phase": "cred", "enabled": True}}
    hits = verb_index.search("ad da", entries=entries, manifests={}, limit=3)
    assert hits and hits[0]["verb"] == "ad_enum"


def test_worker_prompt_catalog_excludes_disabled_verbs(monkeypatch):
    from modules import verb_catalog, verb_manifest
    from modules.loop import worker_agentic as wa

    entries = {
        "secretsdump": {"description": "Dump credentials from target", "phase": "cred", "enabled": True},
        "disabled_probe": {"description": "Probe web credentials login", "phase": "enum", "enabled": False},
        "rpcdump": {"description": "Enumerate RPC endpoints", "phase": "enum", "enabled": True},
    }
    monkeypatch.setattr(verb_catalog, "entries", lambda *args, **kwargs: dict(entries))
    monkeypatch.setattr(verb_manifest, "manifests", lambda *args, **kwargs: {})
    catalog = wa.WorkerAgenticMixin._command_catalog_for_prompt(object(), "dump credentials rpc")
    names = [line[2:].split(":", 1)[0] for line in catalog.splitlines() if line.startswith("- ")]
    assert "secretsdump" in names
    assert "rpcdump" in names
    assert "disabled_probe" not in names
    assert names.index("secretsdump") < names.index("rpcdump")
