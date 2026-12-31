"""Stage-cap contract tests for the stub template homes."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from modules import stub_template_sync
from modules.stub_template_sync import (
    STAGE_CAP_BYTES,
    STAGE_CAP_FLOOR_BYTES,
    synchronize,
    verify_stage_cap,
)

REPO_ROOT = Path(stub_template_sync.REPO_ROOT)


def test_tracked_templates_carry_the_canonical_cap() -> None:
    report = dict(verify_stage_cap())
    for relpath, _canonical in stub_template_sync.TRACKED_TEMPLATE_HOMES:
        assert report[str(REPO_ROOT / relpath)] == STAGE_CAP_BYTES


def test_external_homes_match_the_tracked_cap_when_present() -> None:
    report = dict(verify_stage_cap())
    for relpath in stub_template_sync.EXTERNAL_HOME_RELPATHS:
        path = REPO_ROOT / relpath
        if not path.is_file():
            continue
        cap = report[str(path)]
        assert cap in (0, STAGE_CAP_BYTES), f"{relpath} cap is {cap}"


def test_every_reported_cap_is_at_or_above_the_floor() -> None:
    for path, cap in verify_stage_cap():
        if cap:
            assert cap >= STAGE_CAP_FLOOR_BYTES, f"{path} cap {cap} below floor"


def test_cap_covers_a_stage_artifact(tmp_path: Path) -> None:
    fake_root = tmp_path / "repo"
    target_dir = fake_root / "sessions/implant"
    target_dir.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / "sessions/implant/stub.c", target_dir / "stub.c")
    stage = fake_root / "sessions" / "beacon.enc"
    stage.write_bytes(b"0" * 1024)
    original_root = stub_template_sync.REPO_ROOT
    stub_template_sync.REPO_ROOT = fake_root
    try:
        report = dict(verify_stage_cap())
        win_cap = report[str(target_dir / "stub.c")]
        assert win_cap >= stage.stat().st_size
    finally:
        stub_template_sync.REPO_ROOT = original_root


def test_synchronize_is_idempotent_on_a_clean_tree() -> None:
    results = synchronize()
    assert all(action in ("ok", "missing") for _path, action in results)
    again = synchronize()
    assert again == results


def test_synchronize_repairs_a_tampered_tracked_template(tmp_path: Path) -> None:
    source = REPO_ROOT / "sessions/implant/stub.c"
    tampered = source.read_text(encoding="utf-8").replace(
        "#define MAX_PAYLOAD_SIZE (1024 * 1024 * 64)  // 64 MB",
        "#define MAX_PAYLOAD_SIZE (1024 * 1024 * 10)  // 10 MB",
        1,
    )
    fake_root = tmp_path / "repo"
    target_dir = fake_root / "sessions/implant"
    target_dir.mkdir(parents=True)
    (target_dir / "stub.c").write_text(tampered, encoding="utf-8")
    shutil.copyfile(
        REPO_ROOT / "sessions/implant/stub_lin.c",
        target_dir / "stub_lin.c",
    )
    original_root = stub_template_sync.REPO_ROOT
    stub_template_sync.REPO_ROOT = fake_root
    try:
        results = dict(synchronize())
        assert results[str(target_dir / "stub.c")] == "restored"
        assert (target_dir / "stub.c").read_text(encoding="utf-8").count(
            "#define MAX_PAYLOAD_SIZE (1024 * 1024 * 64)"
        ) == 1
    finally:
        stub_template_sync.REPO_ROOT = original_root
        shutil.rmtree(fake_root, ignore_errors=True)


def test_synchronize_fails_closed_without_a_cap_define(tmp_path: Path) -> None:
    fake_root = tmp_path / "repo"
    target_dir = fake_root / "sessions/implant"
    target_dir.mkdir(parents=True)
    (target_dir / "stub.c").write_text("#include <windows.h>\n", encoding="utf-8")
    shutil.copyfile(
        REPO_ROOT / "sessions/implant/stub_lin.c",
        target_dir / "stub_lin.c",
    )
    original_root = stub_template_sync.REPO_ROOT
    stub_template_sync.REPO_ROOT = fake_root
    try:
        with pytest.raises(stub_template_sync.TemplateSyncError):
            synchronize()
    finally:
        stub_template_sync.REPO_ROOT = original_root


def test_stub_carries_no_runtime_vm_escape() -> None:
    stub = (REPO_ROOT / "sessions/implant/stub.c").read_text(encoding="utf-8")
    assert 'GetEnvironmentVariableA("LZ_ALLOW_VM"' not in stub
    assert 'RegGetValueA(HKEY_CURRENT_USER, "Environment", "LZ_ALLOW_VM"' not in stub
    assert "#ifdef LZ_ALLOW_VM" in stub
    assert "#ifdef LZ_LAB_INSECURE_TLS" in stub
    assert "SECURITY_FLAG_IGNORE_CERT_CN_INVALID" in stub


def test_stub_pins_the_stage_digest() -> None:
    stub = (REPO_ROOT / "sessions/implant/stub.c").read_text(encoding="utf-8")
    assert "STAGE_SHA256" in stub
    assert "verify_stage_sha256" in stub
    assert "verify_stage_sha256(raw_payload, raw_len)" in stub


def test_stub_self_destruct_strings_removed() -> None:
    stub = (REPO_ROOT / "sessions/implant/stub.c").read_text(encoding="utf-8")
    assert "Initiating self-destruct" not in stub
    assert "Self-destruct sequence activated" not in stub


def test_lab_compile_flags_read_payload_knobs(monkeypatch) -> None:
    from modules import c2_builder

    monkeypatch.setattr(
        c2_builder,
        "load_payload",
        lambda: {"anti_analysis": {"allow_vm_build": True, "lab_insecure_tls": "yes"}},
    )
    flags = c2_builder._lab_compile_flags()
    assert "-DLZ_ALLOW_VM" in flags
    assert "-DLZ_LAB_INSECURE_TLS" in flags

    monkeypatch.setattr(c2_builder, "load_payload", lambda: {})
    assert c2_builder._lab_compile_flags() == ""
