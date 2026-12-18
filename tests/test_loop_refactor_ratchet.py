"""Ratchet guards for the auto-loop refactor plan."""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_LOOP = _ROOT / "modules" / "loop"

MAX_HOST_CALLS = 442
HOT_FILE_CEILINGS = {
    "worker_agentic.py": 3539,
    "lazy_loop.py": 2992,
    "lazy_runner.py": 2294,
    "engine_core.py": 1904,
    "worker_core.py": 1695,
    "planner_core.py": 1578,
}


def _host_calls(path: Path) -> int:
    return len(re.findall(r"\b_host\(\)", path.read_text(encoding="utf-8")))


def test_legacy_host_calls_never_grow():
    total = sum(_host_calls(path) for path in _LOOP.glob("*.py"))
    assert total <= MAX_HOST_CALLS, f"_host() calls grew to {total}; migrate to LoopContext instead"


def test_hot_loop_files_never_grow():
    for relative, ceiling in HOT_FILE_CEILINGS.items():
        path = (
            (_ROOT / "modules" / relative)
            if relative == "lazy_loop.py"
            else ((_ROOT / "modules" / "lazy_runner.py") if relative == "lazy_runner.py" else (_LOOP / relative))
        )
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= ceiling, f"{relative} grew to {lines} lines (ceiling {ceiling})"


def test_loop_context_boundary_is_importable_without_lazy_loop_cycle():
    from modules.loop.context import LoopContext, LoopPorts, LoopRuntime

    assert LoopRuntime.context().task_id == ""
    assert LoopContext.for_task("t0001").ports.__class__ is LoopPorts
