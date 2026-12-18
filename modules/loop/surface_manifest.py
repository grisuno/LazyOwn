"""Declarative parity manifest for operator loop surfaces.

The manifest is the single source describing which pages, JSON routes,
templates, CLI entry points and dashboard tabs expose each loop workflow.
Tests compare it against the Flask blueprint, templates and TUI sources so
adding a surface in one layer without the others fails loudly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Surface:
    """One operator surface exposed across layers."""

    key: str
    page: str
    template: str
    api: tuple[str, ...]
    cli: str = ""
    tui_tab: str = ""
    gui: str = ""


SURFACES: tuple[Surface, ...] = (
    Surface(
        key="skills",
        page="/loop/skills",
        template="loop_skills.html",
        api=("/api/loop/skills",),
        cli="lazy_skill",
        tui_tab="Skills",
        gui="skills",
    ),
    Surface(
        key="configurator",
        page="/loop/configurator",
        template="loop_configurator.html",
        api=("/api/loop/configurator", "/api/loop/options"),
        cli="lazy_skill",
        tui_tab="Config",
        gui="config",
    ),
    Surface(
        key="labs",
        page="/loop/labs",
        template="loop_labs.html",
        api=("/api/loop/labs",),
        cli="lazy_skill",
        tui_tab="Labs",
        gui="labs",
    ),
    Surface(
        key="llm",
        page="/loop/llm",
        template="loop_llm.html",
        api=(
            "/api/loop/llm/health",
            "/api/loop/llm/retry",
            "/api/loop/llm/profile",
            "/api/llm/context/summary",
        ),
        cli="lazy_llm",
        tui_tab="Config",
        gui="loops.model",
    ),
    Surface(
        key="research",
        page="/loop/research",
        template="loop_research.html",
        api=(
            "/api/loop/task/<task_id>/plan",
            "/api/loop/task/<task_id>/capabilities",
            "/api/loop/task/<task_id>/web",
            "/api/loop/task/<task_id>/identity",
            "/api/loop/task/<task_id>/objectives",
            "/api/loop/task/<task_id>/signals",
            "/api/loop/task/<task_id>/chains",
            "/api/loop/task/<task_id>/apt-distil",
            "/api/loop/apt-distil",
            "/api/loop/apt-distil/scan",
            "/api/loop/gyms",
            "/api/loop/gyms/epochs",
            "/api/loop/pivots",
            "/api/loop/experiments",
            "/api/loop/flags",
            "/api/loop/stream",
        ),
        cli="lazy_task",
        tui_tab="Research",
        gui="research",
    ),
)


def manifest() -> list[dict[str, Any]]:
    """Return every surface as a JSON-safe mapping."""
    return [
        {
            "key": surface.key,
            "page": surface.page,
            "template": surface.template,
            "api": list(surface.api),
            "cli": surface.cli,
            "tui_tab": surface.tui_tab,
            "gui": surface.gui,
        }
        for surface in SURFACES
    ]


def by_key(key: str) -> Surface | None:
    """Return one surface by key, or ``None`` when unknown."""
    for surface in SURFACES:
        if surface.key == str(key or ""):
            return surface
    return None


__all__ = ["SURFACES", "Surface", "by_key", "manifest"]
