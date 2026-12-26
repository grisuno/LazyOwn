"""DPO repair pairs store the real inference prompt, not a synthetic one."""

from __future__ import annotations

from types import SimpleNamespace

from modules.loop import codemode_lessons
from modules.loop import paths as loop_paths


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)


class _Worker:
    """Minimal stand-in exposing the code-mode prompt builder."""

    def __init__(self) -> None:
        from modules.loop import worker_lazymode as lm

        worker = self

        class _W(lm.WorkerLazymodeMixin):
            def _recent_facts(self):
                return "fact: target responds"

            def _target_state_block(self, target):
                return "KNOWN TARGET STATE"

            def _world_full_block(self, target):
                return "world_model hosts=1"

            def _codemode_cheatsheet_block(self, intent, target):
                return ""

            def _sdk_surface(self):
                return "lazy.sh(command) - run a shell command"

        self._impl = _W()
        del worker

    def prompt(self, intent_text: str, target: str) -> str:
        return self._impl._codemode_prompt(SimpleNamespace(text=intent_text), target)


def test_repair_pair_prompt_matches_real_codegen_prompt(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    worker = _Worker()
    base_prompt = worker.prompt("enumerate the web surface", "10.0.0.5")
    row = codemode_lessons.record_lesson(
        task_id="t1",
        intent="enumerate the web surface",
        errors=["NameError: name 'x' is not defined"],
        solution="define x",
        resolved=True,
        attempts=1,
        previous_script="result = x",
        current_script="x = 1\nresult = x",
        toolchain="python",
        prompt=base_prompt,
    )
    assert row is not None
    pairs = codemode_lessons.load_repair_pairs()
    assert pairs
    stored = pairs[-1]["prompt"]
    assert stored == base_prompt[: len(stored)]
    assert "SDK surface (call paths):" in stored
    assert "INTENT: enumerate the web surface" in stored
    assert stored == base_prompt


def test_direct_repair_pair_prompt_is_bounded(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    long_prompt = "x" * (codemode_lessons.MAX_PAIR_PROMPT_CHARS + 500)
    row = codemode_lessons.record_repair_pair(
        task_id="t1",
        intent="probe",
        error="NameError: x",
        previous_script="bad",
        current_script="good",
        prompt=long_prompt,
    )
    assert row is not None
    assert len(row["prompt"]) == codemode_lessons.MAX_PAIR_PROMPT_CHARS
    fallback = codemode_lessons.record_repair_pair(
        task_id="t1", intent="probe", error="NameError: x", previous_script="bad", current_script="good"
    )
    assert fallback is not None
    assert "Repair this code-mode script" in fallback["prompt"]
