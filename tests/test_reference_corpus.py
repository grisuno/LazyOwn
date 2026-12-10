import json
from pathlib import Path

import pytest

from modules import reference_corpus as rc


def test_root_disabled(monkeypatch):
    monkeypatch.setattr(rc.config, "reference_corpus_config", lambda: {"enabled": False})
    assert rc.reference_root() is None


def test_root_env_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("LAZYOWN_REFERENCE_CORPUS", str(tmp_path / "explicit"))
    monkeypatch.setattr(rc.config, "reference_corpus_config", lambda: {"enabled": True, "root": "ignored"})
    assert rc.reference_root() == tmp_path / "explicit"


def test_root_configured_relative(monkeypatch, tmp_path):
    monkeypatch.delenv("LAZYOWN_REFERENCE_CORPUS", raising=False)
    monkeypatch.setattr(rc.config, "reference_corpus_config", lambda: {"enabled": True, "root": "sessions/local-ref"})
    assert rc.reference_root() == rc.REPO_ROOT / "sessions" / "local-ref"


def test_root_defaults_to_gym_storage(monkeypatch, tmp_path):
    monkeypatch.delenv("LAZYOWN_REFERENCE_CORPUS", raising=False)
    monkeypatch.setattr(rc.config, "reference_corpus_config", lambda: {"enabled": True, "root": ""})
    monkeypatch.setattr(rc.config, "gym_install_path", lambda: tmp_path / "gym")
    assert rc.reference_root() == tmp_path / "gym" / "reference-corpus"


def test_mask_secrets():
    raw = (
        "password=hunter2 token: abc123 Bearer eyJhbGciOi.payload.sig "
        "AKIAABCDEFGHIJKLMNOP 0123456789abcdef0123456789abcdef:0123456789abcdef0123456789abcdef"
    )
    masked = rc.mask_secrets(raw)
    for secret in ("hunter2", "abc123", "AKIAABCDEFGHIJKLMNOP", "0123456789abcdef0123456789abcdef"):
        assert secret not in masked
    assert "***" in masked


def test_pseudonymize_stable():
    first = rc.pseudonymize("Host-A", "salt")
    assert first == rc.pseudonymize("host-a", "salt")
    assert first != rc.pseudonymize("host-a", "other")
    assert len(first) == 12
    assert rc.pseudonymize("", "salt") == "unknown"


def test_weak_label_monotonic():
    window = rc.LabelWindow(start=10.0, end=20.0, techniques=("T1",), confidence=1.0)
    center = rc.weak_label(15.0, [window])
    edge = rc.weak_label(10.5, [window])
    assert center == ("T1", 1.0)
    assert 0 < edge[1] < center[1]
    assert rc.weak_label(25.0, [window]) == ("", 0.0)


def test_iter_raw_lines_caps(tmp_path):
    path = tmp_path / "a.log"
    path.write_text("\n".join("x" * 10 for _ in range(5)) + "\n", encoding="utf-8")
    assert len(list(rc.iter_raw_lines(path, max_bytes=25))) == 2


def test_iter_raw_lines_truncates_giant_line_to_cap(tmp_path):
    path = tmp_path / "giant.log"
    path.write_text("x" * 5000 + "\nshort\n", encoding="utf-8")
    rows = list(rc.iter_raw_lines(path, max_line=100))
    assert rows[0] == "x" * 100
    assert rows[1] == "short"


def test_iter_raw_lines_gzip(tmp_path):
    import gzip

    path = tmp_path / "a.log.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write("one\ntwo\n")
    assert list(rc.iter_raw_lines(path)) == ["one", "two"]


def test_normalize_row(tmp_path):
    row = {
        "@timestamp": "2026-01-01T00:00:00Z",
        "host": {"name": "ws01"},
        "event": {"dataset": "endpoint", "severity": "High"},
        "rule": {"name": "Alert One"},
        "password": "hunter2",
    }
    event = rc.normalize_row(
        row,
        {"endpoint": "endpoint"},
        {"alert one": "T1001"},
        [],
        "salt",
        raw_ref="a:1",
    )
    assert event is not None
    assert event.sensor_class == "endpoint"
    assert event.technique == "T1001"
    assert event.severity == "high"
    assert event.host_id == rc.pseudonymize("ws01", "salt")
    assert "hunter2" not in json.dumps(event.to_dict())


def test_normalize_row_requires_timestamp():
    assert rc.normalize_row({"host": {"name": "ws01"}}, {}, {}, [], "salt") is None


def _seed_corpus(root: Path) -> None:
    (root / "raw").mkdir(parents=True)
    (root / "mappings").mkdir()
    (root / "labels").mkdir()
    (root / "mappings" / "sensors.yaml").write_text("sensors:\n  endpoint: endpoint\n", encoding="utf-8")
    (root / "mappings" / "techniques.yaml").write_text("techniques:\n  alert one: T1001\n", encoding="utf-8")
    (root / "labels" / "windows.yaml").write_text(
        "windows:\n  - start: 100\n    end: 200\n    techniques: [T1001]\n    confidence: 0.8\n",
        encoding="utf-8",
    )
    rows = [
        {"ts": 120, "host": {"name": "ws01"}, "event": {"dataset": "endpoint"}, "rule": {"name": "Alert One"}},
        {"ts": 180, "host": {"name": "ws01"}, "event": {"dataset": "endpoint"}, "rule": {"name": "Alert One"}},
        {"ts": 300, "host": {"name": "ws02"}, "event": {"dataset": "endpoint"}, "rule": {"name": "Alert One"}},
        {"host": {"name": "ws02"}, "rule": {"name": "Alert One"}},
        "not-json",
    ]
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    (root / "raw" / "events.ndjson").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_ingest_and_priors(tmp_path, monkeypatch):
    root = tmp_path / "corpus"
    _seed_corpus(root)
    monkeypatch.setattr(rc.config, "reference_corpus_config", lambda: {"enabled": True, "pseudonymize": True})
    report = rc.ingest(root)
    assert report.files == 1
    assert report.written == 3
    assert report.skipped == 2
    assert report.reasons.get("no-timestamp") == 1
    assert report.reasons.get("not-json") == 1
    events = list(rc.read_events(root))
    assert len(events) == 3
    priors = rc.aggregate_priors(events, rc.load_windows(root))
    entry = priors["techniques"]["T1001"]
    assert entry["n_attack"] == 2
    assert entry["n_baseline"] == 1
    assert entry["rr"] > 1
    assert priors["exposure_minutes"]["attack"] > 0
    destination = root / "derived" / "priors" / "detection.json"
    rc.write_priors(priors, destination)
    assert rc.load_priors(root)["schema"] == rc.SCHEMA_PRIORS


def test_command_secrets_and_redaction():
    command = "bloodhound -u Administrator -p 'DomainAdminPassword.' -ns 10.0.0.5"
    secrets = rc.command_secrets(command)
    assert secrets == {"DomainAdminPassword."}
    assert rc.command_secrets("nmap -p 80 10.0.0.5") == set()
    output = "Executing bloodhound -p 'DomainAdminPassword.' against host"
    assert "DomainAdminPassword." not in rc.redact_values(output, secrets)


def test_status_uses_manifest(tmp_path, monkeypatch):
    root = tmp_path / "corpus"
    _seed_corpus(root)
    monkeypatch.setattr(rc.config, "reference_corpus_config", lambda: {"enabled": True, "pseudonymize": True})
    rc.ingest(root)
    data = rc.status(root)
    assert data["events"] == 3


def test_command_failed_ignores_zero_count_summaries():
    assert rc._command_failed("scan finished\n0 errors, 0 failures") is False
    assert rc._command_failed("no errors reported") is False
    assert rc._command_failed("scan finished\nconnection refused") is True
    assert rc._command_failed("process exited with exit code 2") is True


def test_planner_priors_from_replay(tmp_path):
    path = tmp_path / "replay.jsonl"
    rows = [
        {"command": "nmap -sV 10.0.0.5", "output": "22/tcp open"},
        {"command": "nmap -sV 10.0.0.6", "output": "connection refused"},
        {"command": "bloodhound 10.0.0.5", "output": "found 8 users"},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    priors = rc.planner_priors_from_replay(path)
    assert priors["samples"]["nmap"] == 2
    assert priors["classes"]["nmap"] == 0.5
    assert priors["classes"]["bloodhound"] == pytest.approx(2 / 3, abs=1e-4)


def test_calibration_from_priors():
    class Rule:
        rule_id = "LAZ-X"
        mitre_technique = "T1003.006"
        base_probability = 0.5

    priors = {"techniques": {"T1003.006": {"rr_low": 2.0}}}
    out = rc.calibration_from_priors(priors, [Rule()], weight=0.5)
    assert out["LAZ-X"] == pytest.approx(round(0.5 * (2.0**0.5), 4))


def test_calibration_prefers_exact_technique():
    class Rule:
        rule_id = "LAZ-Y"
        mitre_technique = "T1078.004"
        base_probability = 0.5

    priors = {
        "techniques": {
            "T1078": {"rr_low": 16.0},
            "T1078.004": {"rr_low": 0.25},
        }
    }
    out = rc.calibration_from_priors(priors, [Rule()], weight=0.5)
    assert out["LAZ-Y"] == pytest.approx(round(0.5 * (0.25**0.5), 4))


def test_lessons_from_traffic(tmp_path):
    task_dir = tmp_path / "t0009"
    task_dir.mkdir()
    (task_dir / "exp_t0009.json").write_text("{}", encoding="utf-8")
    (task_dir / "traffic_t0009.jsonl").write_text(
        json.dumps({"command": "secretsdump 10.0.0.5", "output": "access denied for user", "digest": "abc"})
        + "\n",
        encoding="utf-8",
    )
    lessons = rc.lessons_from_traffic("t0009", sessions_dir=tmp_path)
    assert lessons
    assert lessons[0]["tool_class"] == "secretsdump"
    assert "alternate privilege path" in lessons[0]["lesson"]


def test_scrub_tree_removes_command_secrets(tmp_path):
    traffic = tmp_path / "traffic.jsonl"
    traffic.write_text(
        json.dumps(
            {
                "command": "atomic_shell -user Administrator -password Sup3rSecret",
                "output": "connected with Sup3rSecret",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    note = tmp_path / "note.md"
    note.write_text("password Sup3rSecret leaked here", encoding="utf-8")
    assert rc.scrub_tree(tmp_path) == 2
    assert "Sup3rSecret" not in traffic.read_text()
    assert "Sup3rSecret" not in note.read_text()


def test_append_lessons_deduplicates(tmp_path):
    root = tmp_path / "corpus"
    lesson = {"id": "a", "lesson": "one"}
    assert rc.append_lessons(root, [lesson, lesson]) == 1
    assert rc.append_lessons(root, [lesson]) == 0
    assert [row["id"] for row in rc.load_lessons(root)] == ["a"]


def test_status_absent_root(monkeypatch, tmp_path):
    monkeypatch.delenv("LAZYOWN_REFERENCE_CORPUS", raising=False)
    monkeypatch.setattr(rc.config, "reference_corpus_config", lambda: {"enabled": True, "root": ""})
    monkeypatch.setattr(rc.config, "gym_install_path", lambda: tmp_path / "missing")
    data = rc.status()
    assert data["enabled"] is True
    assert data["ready"] is False
    assert data["events"] == 0


def test_corpus_ready(tmp_path):
    assert rc.corpus_ready(tmp_path) is True
    assert rc.corpus_ready(tmp_path / "absent") is False


def test_command_secrets_ignores_port_specs_but_keeps_passwords():
    assert rc.command_secrets("nmap -p 80,443 10.0.0.5") == set()
    assert rc.command_secrets("nmap -p 1-1024 10.0.0.5") == set()
    assert rc.command_secrets("nmap -p http,https 10.0.0.5") == set()
    assert rc.command_secrets("sudo nmap -p http,https 10.0.0.5") == set()
    assert rc.command_secrets("sshpass -p S3cr3tP@ss ssh u@h") == {"S3cr3tP@ss"}
    command = "nmap -p 80,443 10.0.0.5"
    assert "80,443" in rc.redact_values(command, rc.command_secrets(command))


def test_verify_checksums_handles_filenames_with_spaces(tmp_path):
    import hashlib

    target = tmp_path / "a b.txt"
    target.write_text("x", encoding="utf-8")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{digest}  a b.txt\n", encoding="utf-8")
    result = rc.verify_checksums(tmp_path)
    assert result == {"checked": 1, "ok": 1, "bad": 0, "missing": 0}


def test_local_salt_lives_outside_the_corpus(tmp_path, monkeypatch):
    override = tmp_path / "salt-store" / "corpus.salt"
    monkeypatch.setenv("LAZYOWN_CORPUS_SALT", str(override))
    root = tmp_path / "corpus"
    root.mkdir()
    salt = rc.local_salt(root)
    assert override.read_text(encoding="utf-8").strip() == salt
    assert not (root / "labels" / "salt.txt").exists()
    assert rc.local_salt(root) == salt


def test_local_salt_path_is_stable_per_root(tmp_path):
    first = rc.salt_path(tmp_path / "a")
    second = rc.salt_path(tmp_path / "a")
    other = rc.salt_path(tmp_path / "b")
    assert first == second
    assert first != other
    assert tmp_path not in first.parents


def test_local_salt_warns_about_legacy_in_tree_salt(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("LAZYOWN_CORPUS_SALT", str(tmp_path / "salt-store" / "corpus.salt"))
    root = tmp_path / "corpus"
    (root / "labels").mkdir(parents=True)
    (root / "labels" / "salt.txt").write_text("legacy-salt\n", encoding="utf-8")
    with caplog.at_level("WARNING"):
        assert rc.local_salt(root) == "legacy-salt"
    assert "inside the corpus tree" in caplog.text
