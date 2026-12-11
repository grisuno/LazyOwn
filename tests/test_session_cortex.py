"""Unit tests for the session cortex, manifest and campaign memory."""

from __future__ import annotations

import json
import os

import pytest

from modules.campaign_store import CampaignStore
from modules.session_cortex import MANIFEST_FILENAME, SessionCortex


class _Bus:
    def __init__(self) -> None:
        self.events = []

    def record(self, event, sinks=None):
        self.events.append((event, tuple(sinks or ())))
        return {"world_model": True}


@pytest.fixture
def sessions(tmp_path):
    root = tmp_path / "sessions"
    (root / "lazy").mkdir(parents=True)
    (root / "scan_10.0.0.5.nmap").write_text("22/tcp open ssh\n", encoding="utf-8")
    (root / "credentials_10.0.0.5.txt").write_text("admin:s3cret\n", encoding="utf-8")
    (root / "attribution_t0001.json").write_text(json.dumps({"nmap": {"ok": 1}}), encoding="utf-8")
    (root / "evil_bloodhound.zip").write_bytes(b"PK\x03\x04collection")
    (root / "events.jsonl").write_text(
        json.dumps({"ts": 1.0, "event_type": "whoami", "source": "cli", "target": "10.0.0.5", "payload": {}}) + "\n",
        encoding="utf-8",
    )
    (root / "lazy" / "traffic_t0001.jsonl").write_text(
        json.dumps({"ts": 2.0, "kind": "bash", "command": "id", "output": "uid=0", "meta": {}}) + "\n",
        encoding="utf-8",
    )
    return root


@pytest.fixture
def store(sessions):
    instance = CampaignStore(sessions / "db" / "campaign.db")
    instance.initialize()
    yield instance
    instance.close()


@pytest.fixture
def bus():
    return _Bus()


def _cortex(sessions, store, bus, **kwargs):
    return SessionCortex(sessions, store, bus=bus, **kwargs)


def _manifest(sessions):
    return json.loads((sessions / MANIFEST_FILENAME).read_text(encoding="utf-8"))


def test_index_writes_manifest_and_fuses_summaries(sessions, store, bus):
    result = _cortex(sessions, store, bus).index()
    assert result.indexed == 6
    assert result.fused == 4
    assert result.errors == 0
    assert result.ledger_events == 2
    assert len(bus.events) == 4
    paths = {row["path"] for row in _manifest(sessions)["artifacts"]}
    assert "scan_10.0.0.5.nmap" in paths
    assert "campaign_index.json" not in paths
    assert not any(path.startswith("db/") for path in paths)


def test_index_is_idempotent(sessions, store, bus):
    cortex = _cortex(sessions, store, bus)
    cortex.index()
    second = cortex.index()
    assert second.changed == 0
    assert second.fused == 0
    assert len(bus.events) == 4


def test_changed_artifact_is_refused(sessions, store, bus):
    cortex = _cortex(sessions, store, bus)
    cortex.index()
    with (sessions / "credentials_10.0.0.5.txt").open("a", encoding="utf-8") as handle:
        handle.write("operator:another\n")
    result = cortex.index()
    assert result.changed == 1
    assert result.fused == 1
    assert len(bus.events) == 5


def test_runtime_start_tags_prior_memory(sessions, store, bus):
    old = 1_600_000_000.0
    os.utime(sessions / "credentials_10.0.0.5.txt", (old, old))
    cortex = _cortex(sessions, store, bus, runtime_start=old + 60)
    cortex.index()
    rows = {row["path"]: row for row in _manifest(sessions)["artifacts"]}
    assert rows["credentials_10.0.0.5.txt"]["provenance"] == "prior"
    assert rows["scan_10.0.0.5.nmap"]["provenance"] == "campaign"


def test_fusion_event_is_untrusted_and_never_executes(sessions, store, bus):
    (sessions / "notes.txt").write_text("$(touch /tmp/pwned)", encoding="utf-8")
    _cortex(sessions, store, bus).index()
    event, sinks = bus.events[0]
    assert event.source.startswith("cortex:")
    assert event.metadata["trust"] == "untrusted"
    assert "world_model" in sinks
    assert not (sessions / "pwned").exists()


def test_symlink_escape_is_rejected(sessions, store, bus, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (sessions / "link.txt").symlink_to(outside)
    result = _cortex(sessions, store, bus).index()
    assert result.errors >= 1
    paths = {row["path"] for row in _manifest(sessions)["artifacts"]}
    assert "link.txt" not in paths


def test_memory_recalls_campaign_facts(sessions, store, bus):
    cortex = _cortex(sessions, store, bus)
    cortex.index()
    memory = cortex.memory()
    assert memory.index() >= 2
    assert "whoami" in memory.recall("whoami")
    assert memory.search("bash id")


def test_status_and_watch(sessions, store, bus):
    cortex = _cortex(sessions, store, bus)
    cortex.index()
    status = cortex.status()
    assert status["artifacts"] == 6
    assert status["by_kind"]["scan"] == 1
    result = cortex.watch(iterations=2, sleep=lambda _seconds: None)
    assert result.indexed == 6
    assert _manifest(sessions)["version"] == 1


def test_prior_artifact_is_memory_not_outcome(sessions, store, bus):
    old = 1_600_000_000.0
    os.utime(sessions / "credentials_10.0.0.5.txt", (old, old))
    cortex = _cortex(sessions, store, bus, runtime_start=old + 60)
    cortex.index()
    assert not [event for event, _sinks in bus.events if "credentials" in event.source]
    memory = cortex.memory()
    memory.index()
    assert "prior" in memory.recall("credentials")
