"""Regression tests for the CodeQL backlog v7 (paths, commands, SSRF, hashing)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from modules import auto_registry, custom_tools, execution_integrity, loop_audit, wire_capture
from modules.loop import chat_uploads, content_policy, evidence_blobs, host_triage, skills_admin, workspace


def test_safe_run_argv_runs_known_program_and_rejects_missing(monkeypatch):
    from core.safe_exec import safe_run_argv

    result = safe_run_argv(["printf", "ok"])
    assert result.stdout == "ok"
    with pytest.raises(FileNotFoundError):
        safe_run_argv(["lazyown-definitely-missing-binary"])


def test_streaming_children_scrub_secret_environment(monkeypatch):
    monkeypatch.setenv("LAZYOWN_V7_API_KEY", "leak-me-please")
    output = auto_registry.execute_streaming("printf '%s' \"$LAZYOWN_V7_API_KEY\"")
    assert "leak-me-please" not in output


def test_custom_tool_http_rejects_control_url_and_header_injection(monkeypatch):
    monkeypatch.setattr("modules.notify.url_allowed", lambda _url: (True, "ok"))
    bad_url = custom_tools.test_tool(
        {"kind": "http", "target": "https://example.test/\nInjected: 1", "method": "GET"}, arg=""
    )
    assert bad_url["is_error"] is True and "invalid URL" in bad_url["output"]
    bad_header = custom_tools.test_tool(
        {
            "kind": "http",
            "target": "https://example.test/{arg}",
            "method": "GET",
            "headers": {"X-Test": "value\r\nInjected: 1"},
        },
        arg="",
    )
    assert bad_header["is_error"] is True and "invalid http header" in bad_header["output"]


def test_skill_admin_confines_symlink_and_parent_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("LAZYOWN_SKILLS_DIR", str(tmp_path / "skills"))
    skills_admin.create_skill({"name": "demo", "description": "demo", "instructions": "body"})
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = tmp_path / "skills" / "demo" / "link.txt"
    link.symlink_to(outside)
    with pytest.raises(ValueError):
        skills_admin.read_file("demo", "link.txt")
    with pytest.raises(ValueError):
        skills_admin.write_file("demo", "../escape.txt", "x")


def test_chat_uploads_reject_control_and_traversal_names(tmp_path, monkeypatch):
    import modules.loop.paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    with pytest.raises(ValueError):
        chat_uploads.save_uploads([("bad\x07.txt", b"x")], scope="task", owner="t1")
    with pytest.raises(ValueError):
        chat_uploads.save_uploads([("x.txt", b"x")], scope="task", owner="../escape")
    saved = chat_uploads.save_uploads([("safe.txt", b"ok")], scope="task", owner="t1")
    assert Path(saved[0]["abs"]).resolve().is_relative_to(tmp_path.resolve())


def test_loop_audit_task_id_cannot_escape_audit_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_audit, "AUDIT_DIR", tmp_path)
    path = loop_audit.audit_path("../escape")
    assert path.parent == tmp_path.resolve()
    audit = loop_audit.LoopAudit("../escape")
    audit.record("probe", detail="ok")
    assert audit.path.parent == tmp_path.resolve()
    assert all(item.resolve().is_relative_to(tmp_path.resolve()) for item in tmp_path.rglob("*"))


def test_host_triage_refuses_paths_outside_allowed_roots():
    with pytest.raises(ValueError):
        host_triage._confined_triage_path("/proc/self/environ")


def test_evidence_blobs_and_wire_store_confine_task_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence_blobs, "BASE_DIR", tmp_path / "blobs")
    assert evidence_blobs._index_path("../escape").parent == (tmp_path / "blobs" / "tasks").resolve()
    record = evidence_blobs.put("../escape", b"payload")
    assert record["bytes"] == 7
    store = wire_capture.WireStore("../../escape", base_dir=tmp_path / "wire")
    assert store.directory.parent == (tmp_path / "wire").resolve()
    assert store.capture("a" * 64, "data") == "a" * 64


def test_execution_integrity_digest_is_sha256_and_provenance_confined(tmp_path):
    assert execution_integrity._sha256_bytes(b"abc") == hashlib.sha256(b"abc").hexdigest()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    outside = tmp_path / "outside.xml"
    outside.write_text("<nmaprun/>", encoding="utf-8")
    assert execution_integrity.artifact_provenance(outside, sessions_dir=sessions) is None


def test_content_policy_strips_all_control_ranges_but_keeps_whitespace():
    controls = "".join(chr(code) for code in range(0x00, 0x20) if code not in (0x09, 0x0A, 0x0D))
    controls += "\x7f\u200b\u202e\u2066\ufeff"
    cleaned = content_policy.strip_control(f"a{controls}b")
    assert cleaned == "ab"
    assert content_policy.strip_control("a\tb\nc\rd") == "a\tb\nc\rd"


def test_auto_registry_quotes_untrusted_target_tokens():
    command = auto_registry.build_command("auto_pwn", "10.0.0.5; rm -rf /")
    assert "'10.0.0.5;'" in command
    steps = auto_registry.steps_for("lazy addon demo 10.0.0.5;id", "")
    assert steps == ["lazy_addon run demo --target '10.0.0.5;id'"]


def test_workspace_resolves_relative_root_and_rejects_controls(tmp_path, monkeypatch):
    import modules.loop.paths as loop_paths

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(
        workspace,
        "_config",
        lambda: {"enabled": True, "root": "ws", "max_file_bytes": 1000, "max_list": 10, "allow_delete": False},
    )
    assert workspace.resolve_path(".") == (tmp_path / "ws").resolve()
    with pytest.raises(ValueError):
        workspace.resolve_path("bad\x07name")
