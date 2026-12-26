"""Code-mode repair-pair persistence contracts."""

from __future__ import annotations

from modules.loop import codemode_lessons, paths


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(
        codemode_lessons,
        "_pair_settings",
        lambda: {"enabled": True, "max_rows": 2, "max_script_chars": 2000},
    )


def test_record_lesson_persists_redacted_pair_and_caps_rows(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    secret = "password=Sup3rS3cret123"
    for index in range(3):
        codemode_lessons.record_lesson(
            task_id=f"task-{index}",
            intent="repair script",
            errors=["NameError: missing"],
            solution="# FIX: defined name",
            resolved=True,
            attempts=1,
            previous_script=f"api_key = '{secret}'\nresult = missing",
            current_script=f"api_key = '{secret}'\nresult = {{'ok': True}}",
            toolchain="python",
        )
    rows = codemode_lessons.load_repair_pairs(10)
    assert len(rows) == 2
    assert rows[-1]["task_id"] == "task-2"
    assert secret not in rows[-1]["rejected"]
    assert secret not in rows[-1]["chosen"]
    assert rows[-1]["resolved"] is True
    assert codemode_lessons._pairs_path().stat().st_mode & 0o777 == 0o600


def test_record_repair_pair_requires_both_scripts(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    assert codemode_lessons.record_repair_pair(previous_script="", current_script="x") is None
    row = codemode_lessons.record_repair_pair(
        task_id="t", intent="x", error="boom", previous_script="a=1", current_script="a=2"
    )
    assert row and row["error_signature"]
