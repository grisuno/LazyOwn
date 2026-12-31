"""Code-mode prompt keeps an invariant byte-identical prefix for KV cache reuse."""

from __future__ import annotations

import os
from types import SimpleNamespace

from modules.loop import worker_lazymode as lm


class _Worker(lm.WorkerLazymodeMixin):
    def _recent_facts(self) -> str:
        return "fact: target responds"

    def _target_state_block(self, target: str) -> str:
        return f"KNOWN TARGET STATE {target}"

    def _world_full_block(self, target: str) -> str:
        return f"world_model target={target}"

    def _codemode_cheatsheet_block(self, intent, target: str) -> str:
        return f"cheatsheet for {intent.text}"

    def _sdk_surface(self) -> str:
        return "lazy.sh(command) - run a shell command\nlazy.world.host(target) - read host"


def test_prompts_for_different_intents_and_targets_share_stable_prefix():
    worker = _Worker()
    first = worker._codemode_prompt(SimpleNamespace(text="alpha intent"), "10.0.0.1")
    second = worker._codemode_prompt(SimpleNamespace(text="omega intent"), "10.0.0.2")
    marker = "```\n\nINTENT:"
    stable_first = first[: first.index(marker) + 3]
    stable_second = second[: second.index(marker) + 3]
    assert stable_first == stable_second
    assert stable_first.endswith("```")
    prefix = os.path.commonprefix([first, second])
    assert prefix.startswith(stable_first)
    assert "SDK surface (call paths):" in stable_first
    assert "Rules:" in stable_first
    assert "Example:" in stable_first
    assert "Output ONLY a single ```python code block." in stable_first
    assert "alpha intent" not in stable_first and "omega intent" not in stable_first
    assert first.index("KNOWN TARGET STATE 10.0.0.1") > first.index("INTENT:")
    assert "world_model target=10.0.0.1" in first
    assert "cheatsheet for alpha intent" in first


def test_codemode_prompt_injects_campaign_consolidation_and_announces_it(monkeypatch):
    from modules.loop import campaign_consolidator

    events: list[tuple] = []

    class _Activity:
        def emit(self, *args, **kwargs):
            events.append((args, kwargs))

    worker = _Worker()
    worker.task_id = "t1"
    worker.name = "worker-1"
    worker.activity = _Activity()
    monkeypatch.setattr(
        campaign_consolidator,
        "prompt_block",
        lambda task_id="", campaign_id="", max_chars=900: "[campaign c1]\navoid repeating:\n- blocked 3x",
    )
    prompt = worker._codemode_prompt(SimpleNamespace(text="enumerate web", node_id=4), "10.0.0.1")
    assert "[campaign c1]" in prompt
    assert any(args[1] == "campaign" for args, _kwargs in events)


def test_repair_prompt_keeps_stable_prefix():
    worker = _Worker()
    base = worker._codemode_prompt(SimpleNamespace(text="enumerate web"), "10.0.0.1")
    repaired = worker._codemode_repair_prompt(base, "result = broken", "NameError: x", 1, 3)
    assert repaired.startswith(base)
    assert "Repair attempt 1/3" in repaired
