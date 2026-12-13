"""VoidBox behavioural gym contract tests."""

from __future__ import annotations

import json

import pytest

from modules import voidbox_gym

_REPORT = {
    "final_verdict": "malicious",
    "final_score": 87,
    "verdict_reason": "mass file encryption",
    "heuristic_hits": [{"mitre_id": "T1486", "mitre_tactic": "Impact"}, {"mitre_id": "T1059.001"}],
    "processes": [{"name": "loader4.exe"}],
    "connections": [{"remote": "192.168.122.1:8080"}],
    "dns_queries": ["evil.example"],
}

_EVENTS = [
    {"type": "file_write", "detail": "C:\\Temp\\stub.exe"},
    {"type": "registry_set", "detail": "Run key"},
]


@pytest.fixture()
def voidbox_env(tmp_path, monkeypatch):
    """Point the export root at a fixture export."""
    export = tmp_path / "voidbox"
    run = export / "run001"
    run.mkdir(parents=True)
    (run / "report.json").write_text(json.dumps(_REPORT), encoding="utf-8")
    (run / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in _EVENTS), encoding="utf-8")
    monkeypatch.setenv("GYM_INSTALL_PATH", str(export))
    return export


def test_export_dir_prefers_the_alternate_disk_env(voidbox_env):
    assert voidbox_gym.export_dir() == voidbox_env


def test_status_reports_ready_runs(voidbox_env):
    row = voidbox_gym.status()
    assert row["kind"] == "external"
    assert row["ready"] is True
    assert row["runs"] == ["run001"]


def test_catalogue_summarises_each_export(voidbox_env):
    rows = voidbox_gym.catalogue()
    assert len(rows) == 1
    assert rows[0]["verdict"] == "malicious"
    assert rows[0]["score"] == 87
    assert rows[0]["mitre_hits"] == 2
    assert rows[0]["events"] == 2


def test_ingest_captures_playbook_vectors(voidbox_env, tmp_path):
    result = voidbox_gym.ingest("run001", sessions_dir=tmp_path / "sessions")
    assert result["captured"] >= 3
    statuses = {r["vuln_id"]: r["status"] for r in result["records"]}
    assert statuses["voidbox_malicious_verdict"] == "captured"
    assert statuses["voidbox_mitre_hit"] == "captured"
    assert statuses["voidbox_dropped_process"] == "captured"
    record = json.loads((tmp_path / "sessions/ctf/voidbox_malicious_verdict/record.json").read_text(encoding="utf-8"))
    assert record["status"] == "captured"
    assert record["mitre"] == "T1204"


def test_ingest_fails_closed_without_export(tmp_path, monkeypatch):
    monkeypatch.setenv("GYM_INSTALL_PATH", str(tmp_path / "empty"))
    with pytest.raises(FileNotFoundError):
        voidbox_gym.ingest("missing", sessions_dir=tmp_path / "sessions")


def test_scoreboard_aggregates_records(voidbox_env, tmp_path):
    voidbox_gym.ingest("run001", sessions_dir=tmp_path / "sessions")
    board = voidbox_gym.scoreboard(sessions_dir=tmp_path / "sessions")
    assert board["scenario"] == "voidbox"
    assert board["total"] == len(board["runs"])
    assert board["captured"] == board["total"]


def test_get_resolves_playbook_entries():
    entry = voidbox_gym.get("voidbox_malicious_verdict")
    assert entry and entry["mitre"] == "T1204"
    assert voidbox_gym.get("nope") is None


def test_signalman_resolves_the_voidbox_catalogue():
    from modules.ctf_signalman import catalogue_for

    vectors, lookup = catalogue_for("voidbox")
    assert vectors, "voidbox catalogue must not be empty"
    assert lookup("voidbox_malicious_verdict") is not None
