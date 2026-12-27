"""Tests for persistent notification hub, built-in detection pack and APIs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from modules import notification_hub
from modules.loop import paths, state_db


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db = tmp_path / "loop.db"
    monkeypatch.setenv("LAZYOWN_LOOP_DB", str(db))
    monkeypatch.setenv("LAZY_NOTIFY_ALLOW_LOCAL", "1")
    state_db.reset_schema_cache()
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    yield tmp_path
    state_db.reset_schema_cache()


def test_channel_crud_masking_and_destination_reprotection(isolated_db, monkeypatch):
    monkeypatch.setattr(notification_hub, "_validate_config", lambda kind, cfg: None)
    channel = notification_hub.create_channel(
        "ops",
        "webhook",
        {"url": "https://hooks.example/a", "secret": "supersecret"},
    )
    assert channel["config"]["url"].startswith("__masked__")
    assert "supersecret" not in json.dumps(channel)
    stored = notification_hub.get_channel(channel["id"], mask=False)
    assert stored["config"]["secret"] == "supersecret"
    with pytest.raises(ValueError):
        notification_hub.update_channel(channel["id"], {"config": {"url": "https://attacker.example/b"}})
    updated = notification_hub.update_channel(
        channel["id"],
        {"config": {"url": "https://attacker.example/b", "secret": "newsecret"}},
    )
    assert updated["config"]["url"].startswith("__masked__")
    assert notification_hub.get_channel(channel["id"], mask=False)["config"]["secret"] == "newsecret"
    assert notification_hub.delete_channel(channel["id"]) is True
    assert notification_hub.list_channels() == []


def test_filtered_dispatch_and_delivery_journal(isolated_db, monkeypatch):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(notification_hub, "_deliver", lambda channel, title, text: sent.append((channel["name"], title)) or "ok")
    notification_hub.create_channel(
        "only-critical",
        "webhook",
        {"url": "https://hooks.example/a"},
        filter_spec={"min_severity": "high", "include_keywords": ["admin"]},
    )
    low = notification_hub.dispatch_event("finding_created", "low note", "nope", severity="medium")
    assert low == []
    rows = notification_hub.dispatch_event("finding_created", "admin shell", "found", severity="high", task_id="t1")
    assert len(rows) == 1 and rows[0]["state"] == "sent"
    assert sent == [("only-critical", "admin shell")]
    assert notification_hub.stats()["states"]["sent"] == 1


def test_digest_mode_queues_then_flushes(isolated_db, monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(notification_hub, "_deliver", lambda channel, title, text: sent.append(text) or "ok")
    notification_hub.create_channel("digest", "webhook", {"url": "https://hooks.example/a"}, mode="digest")
    notification_hub.set_settings({"digest_minutes": 60})
    rows = notification_hub.dispatch_event("finding_created", "a", "body", severity="high")
    assert rows and rows[0]["state"] == "digest_pending"
    assert sent == []
    flushed = notification_hub.flush_digest(force=True)
    assert len(flushed) == 1 and flushed[0]["state"] == "sent"
    assert "Digest: 1 event" in sent[0]


def test_builtin_detection_pack_imports_drafts_and_indicators(isolated_db):
    from modules.loop import detection_pack, threat_intel_hub

    catalogue = detection_pack.catalogue()
    assert catalogue["counts"]["sigma"] >= 4
    result = detection_pack.import_builtin(actor="admin")
    assert result["imported"] >= 8
    assert result["errors"] == []
    assert len(threat_intel_hub.list_rules("draft")) >= 8
    assert len(threat_intel_hub.list_indicators()) >= 3


def test_notify_routes_and_template_registered():
    from pathlib import Path

    assert Path("templates/loop_notify.html").is_file()
    source = Path("lazyc2/blueprints/loop_security.py").read_text(encoding="utf-8")
    assert "/api/loop/notify/channels" in source
    assert "/api/loop/notify/deliveries" in source
    assert "/api/loop/intel/builtin/import" in source
    assert "/api/loop/security/accounts" in source


def test_host_triage_ports_artifacts_logs_and_env(tmp_path):
    from modules.loop import host_triage

    sessions = tmp_path / "sessions"
    (sessions / "lazy").mkdir(parents=True)
    (sessions / "deception_alerts.jsonl").write_text("{}\n", encoding="utf-8")
    log = tmp_path / "syslog"
    log.write_text("guard_audit.jsonl written for task t1\n", encoding="utf-8")
    dump = (
        "# pid 123\n"
        "HTTP_PROXY=http://127.0.0.1:8888\n"
        "SSL_CERT_FILE=/tmp/mitmproxy-ca-cert.pem\n"
    )
    result = host_triage.run_triage(
        sessions_dir=sessions,
        ports_from="LISTEN 0 128 127.0.0.1:5000 0.0.0.0:*\n",
        log_paths=[str(log)],
        proc_from=dump,
        ports=[5000],
        scan_proc=False,
    )
    checks = {item["check"] for item in result["findings"]}
    assert {"ports", "artifacts", "logs", "process_env"} <= checks
    assert result["count"] >= 4
    assert result["severity_counts"]["high"] >= 2


def test_loop_notifier_emit_bridges_to_hub(isolated_db, monkeypatch):
    from modules import notification_hub
    from modules.loop.stores import Notifier

    sent: list[str] = []
    monkeypatch.setattr(notification_hub, "_deliver", lambda channel, title, text: sent.append(title) or "ok")
    notification_hub.create_channel("loop-webhook", "webhook", {"url": "https://hooks.example/a"}, filter_spec={"min_severity": "high"})
    Notifier().emit("t1", "finding_created", {"finding_id": 7, "name": "admin shell", "severity": "high"})
    assert sent == ["admin shell"]
    rows = notification_hub.deliveries(limit=10)
    assert rows[0]["event_kind"] == "finding_created"
    assert rows[0]["task_id"] == "t1"


def test_skill_upload_zip_is_safe_and_requires_skill_md(tmp_path):
    import io
    import zipfile

    from modules.loop import skill_upload

    def make_zip(files):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return buf.getvalue()

    good = make_zip({"demo/SKILL.md": "---\nname: demo\n---\nbody\n", "demo/helper.txt": "ok"})
    result = skill_upload.import_zip(good, skills_dir=tmp_path, name="demo")
    assert result["skill"] == "demo" and result["files"] == 2
    assert (tmp_path / "demo" / "SKILL.md").is_file()
    with pytest.raises(ValueError):
        skill_upload.import_zip(make_zip({"../evil.txt": "x", "SKILL.md": "x"}), skills_dir=tmp_path)
    inferred = skill_upload.import_zip(make_zip({"a/SKILL.md": "x", "a/helper.txt": "x"}), skills_dir=tmp_path)
    assert inferred["skill"] == "a" and (tmp_path / "a" / "SKILL.md").is_file()
    with pytest.raises(ValueError):
        skill_upload.import_zip(make_zip({"a/readme.txt": "no skill"}), skills_dir=tmp_path, name="noskill")


def test_chat_uploads_are_confined_and_collision_safe(tmp_path):
    from modules.loop import chat_uploads, paths

    original = paths.STORE_DIR
    paths.STORE_DIR = tmp_path
    try:
        first = chat_uploads.save_uploads([("note.txt", b"one")], scope="task", owner="t0001")
        second = chat_uploads.save_uploads([("note.txt", b"two")], scope="task", owner="t0001")
        assert first[0]["name"] == "note.txt"
        assert second[0]["name"] == "note-1.txt"
        assert Path(first[0]["abs"]).read_bytes() == b"one"
        assert chat_uploads.compose_manifest("hello", first).startswith("hello\n\nAttached files:")
        with pytest.raises(ValueError):
            chat_uploads.save_uploads([("x", b"x")], scope="task", owner="../escape")
        with pytest.raises(ValueError):
            chat_uploads.save_uploads([("x", b"x" * (chat_uploads.MAX_FILE_BYTES + 1))], scope="task", owner="t1")
    finally:
        paths.STORE_DIR = original
