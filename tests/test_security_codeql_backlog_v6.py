"""Regression tests for the CodeQL backlog (command/SSRF/ReDoS/paths/hashes)."""

from __future__ import annotations

import hashlib
import stat
import time
from pathlib import Path

import pytest

from modules import custom_tools, lazy_loop, lazy_mentions, notify
from modules.loop import asset_dsl, host_triage, workspace


def test_custom_tool_http_blocks_metadata_and_redirects(monkeypatch):
    from modules.notify import url_allowed

    original = url_allowed
    monkeypatch.setattr("modules.notify.url_allowed", original)
    spec = {"kind": "http", "target": "http://169.254.169.254/latest/{arg}", "method": "GET"}
    out = custom_tools.test_tool(spec, arg="meta-data")
    assert out["is_error"] is True
    assert "url blocked" in out["output"]

    spec = {"kind": "http", "target": "https://example.com/{arg}", "method": "TRACE"}
    out = custom_tools.test_tool(spec, arg="x")
    assert out["is_error"] is True
    assert "unsupported http method" in out["output"]


def test_custom_tool_inline_script_is_list_form():
    spec = {"kind": "script", "target": "inline", "code": "import os\nprint(os.environ['TOOL_ARG'])\n"}
    result = custom_tools.test_tool(spec, arg="$(touch /tmp/lz_should_not_run)")
    assert result["is_error"] is False
    assert "$(touch /tmp/lz_should_not_run)" in result["output"]
    assert not Path("/tmp/lz_should_not_run").exists()


def test_stream_process_ignores_shell_env_and_rejects_nul(monkeypatch):
    import modules.auto_registry as registry

    monkeypatch.setenv("SHELL", "/nonexistent/evil")
    assert registry.execute_streaming("printf safe-shell") == "safe-shell"
    assert "null byte" in registry.execute_streaming("printf\x00bad")


@pytest.mark.parametrize(
    "fn,payload",
    [
        (notify.mask_secrets, "https://" + "u:" * 15000 + "@x" + "a" * 15000),
        (lazy_mentions.parse_mentions, "@[" + "a" * 30000),
        (lazy_loop._split_goal_chunks, "a " * 30000 + "and"),
        (host_triage.parse_listen_endpoints, "listen " + "a" * 40000 + ":80"),
        (asset_dsl._tokens, '"' + "a" * 30000),
    ],
)
def test_redos_patterns_run_in_linear_time(fn, payload):
    start = time.monotonic()
    try:
        fn(payload)
    except ValueError:
        pass
    assert time.monotonic() - start < 0.5


def test_credential_fingerprint_is_keyed_and_stable(tmp_path):
    from core.secrets import credential_fingerprint

    first = credential_fingerprint("admin", "10.0.0.5", "hunter2", sessions_dir=tmp_path)
    assert first == credential_fingerprint("admin", "10.0.0.5", "hunter2", sessions_dir=tmp_path)
    assert first != hashlib.sha256(b"admin:10.0.0.5:hunter2").hexdigest()[:24]
    assert first != credential_fingerprint("admin", "10.0.0.5", "other", sessions_dir=tmp_path)


def test_atomic_store_writes_owner_only(tmp_path):
    from core.atomic_store import append_jsonl, save_json, write_bytes_atomic, write_text_atomic

    p1 = tmp_path / "a.json"
    save_json(p1, {"k": "v"})
    p2 = tmp_path / "b.jsonl"
    append_jsonl(p2, [{"k": "v"}])
    p3 = tmp_path / "c.bin"
    write_bytes_atomic(p3, b"secret")
    p4 = tmp_path / "d.txt"
    write_text_atomic(p4, "secret")
    for path in (p1, p2, p3, p4):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_workspace_rejects_symlink_escape(tmp_path, monkeypatch):
    import modules.loop.paths as loop_paths

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("CANARY")
    root = tmp_path / "ws"
    root.mkdir()
    (root / "link").symlink_to(outside)
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(workspace, "_config", lambda: {"enabled": True, "root": "ws", "max_file_bytes": 1000, "max_list": 10, "allow_delete": False})
    with pytest.raises(ValueError):
        workspace.read_text("link/secret.txt")
    with pytest.raises(ValueError):
        workspace.resolve_path("../outside/secret.txt")


def test_audit_export_confined_to_audit_dir(tmp_path):
    from modules.loop_audit import LoopAudit

    audit = LoopAudit("task1", path=tmp_path / "audit_task1.jsonl")
    audit.record("test.event", detail="ok")
    assert Path(audit.export(fmt="jsonl")["path"]).parent == tmp_path.resolve()
    with pytest.raises(ValueError):
        audit.export(fmt="jsonl", path=str(tmp_path.parent / "escape.jsonl"))


def test_skill_upload_rejects_symlink_and_traversal(tmp_path):
    import io
    import zipfile

    from modules.loop import skill_upload

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("demo/SKILL.md", "---\nname: demo\n---\nbody\n")
    result = skill_upload.import_zip(buf.getvalue(), skills_dir=tmp_path, name="demo")
    assert result["skill"] == "demo"
    assert (tmp_path / "demo" / "SKILL.md").is_file()

    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("../../evil.txt", "x")
    with pytest.raises(ValueError):
        skill_upload.import_zip(bad.getvalue(), skills_dir=tmp_path)
