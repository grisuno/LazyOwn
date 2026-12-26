"""Code-mode lessons are filtered by the runner toolchain."""

from __future__ import annotations

from types import SimpleNamespace

from modules.loop import codemode_lessons
from modules.loop import paths as loop_paths


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)


def test_render_for_prompt_filters_toolchain(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    codemode_lessons.record_lesson(
        task_id="t1",
        intent="python probe",
        errors=["NameError: name 'x' is not defined"],
        solution="define x first",
        resolved=True,
        attempts=1,
        toolchain="python",
    )
    codemode_lessons.record_lesson(
        task_id="t1",
        intent="lua probe",
        errors=["attempt to index a nil value"],
        solution="guard nil",
        resolved=True,
        attempts=1,
        toolchain="lua",
    )
    python_prompt = codemode_lessons.render_for_prompt("probe", toolchain="python")
    assert "NameError" in python_prompt
    assert "nil value" not in python_prompt
    lua_prompt = codemode_lessons.render_for_prompt("probe", toolchain="lua")
    assert "nil value" in lua_prompt
    assert "NameError" not in lua_prompt
    both = codemode_lessons.render_for_prompt("probe")
    assert "NameError" in both and "nil value" in both


def test_worker_cheatsheet_block_uses_worker_language(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from modules.loop import worker_lazymode as lm

    codemode_lessons.record_lesson(
        task_id="t1",
        intent="python probe",
        errors=["NameError: name 'x' is not defined"],
        solution="define x first",
        resolved=True,
        attempts=1,
        toolchain="python",
    )
    codemode_lessons.record_lesson(
        task_id="t1",
        intent="lua probe",
        errors=["attempt to index a nil value"],
        solution="guard nil",
        resolved=True,
        attempts=1,
        toolchain="lua",
    )

    class _W(lm.WorkerLazymodeMixin):
        def _lazymode_payload(self):
            return {}

    block = _W()._codemode_cheatsheet_block(SimpleNamespace(text="probe"), "10.0.0.5")
    assert "NameError" in block and "nil value" not in block

    class _Lua(_W):
        def _lazymode_payload(self):
            return {"loop_lazymode_lang": "lua"}

    lua_block = _Lua()._codemode_cheatsheet_block(SimpleNamespace(text="probe"), "10.0.0.5")
    assert "nil value" in lua_block and "NameError" not in lua_block


def test_record_lesson_uses_real_runner_backend(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    from modules.loop import worker_lazymode as lm

    class _W(lm.WorkerLazymodeMixin):
        task_id = "t1"

    worker = _W()
    worker._record_codemode_lesson(
        SimpleNamespace(text="probe"),
        ["attempt to index a nil value"],
        [],
        ["broken lua"],
        "fixed lua",
        True,
        toolchain="lua",
    )
    rows = codemode_lessons.load_lessons()
    assert rows and rows[-1]["toolchain"] == "lua"
