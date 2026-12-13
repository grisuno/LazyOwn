"""Adversarial-emulation subsystem: one contract per module.

- ``frontier``: per-target intent queue + dependency-safe todo list.
- ``paths``: lazy, orchestrator-configurable store locations.
- ``executor``: execution adapter over ``modules.emulation_runner``.
- ``facade``: ``EmulationService``, the single API every surface uses.

Every consumer (CLI ``op_*``/``ttp_*``/``plan_*``/``emulation_step``, the C2
blueprint and the auto_loop selector) goes through the facade; no surface
reimplements planning, coverage or execution.
"""

from __future__ import annotations

from modules.emulation.executor import EmulationExecutor
from modules.emulation.facade import EmulationService, get_service
from modules.emulation.frontier import Frontier, TodoItem, TodoList

__all__ = [
    "EmulationExecutor",
    "EmulationService",
    "Frontier",
    "TodoItem",
    "TodoList",
    "get_service",
]
