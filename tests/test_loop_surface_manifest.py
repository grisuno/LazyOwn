"""Parity checks between the loop surface manifest and its implementations."""

from __future__ import annotations

from pathlib import Path

from modules.loop import surface_manifest

_ROOT = Path(__file__).resolve().parent.parent


def test_manifest_templates_exist():
    for surface in surface_manifest.SURFACES:
        assert (_ROOT / "templates" / surface.template).is_file(), surface.template


def test_manifest_pages_and_apis_are_declared_in_blueprint():
    source = "\n".join(
        (_ROOT / "lazyc2" / "blueprints" / name).read_text(encoding="utf-8")
        for name in ("loop_console.py", "configurator.py")
    )
    for surface in surface_manifest.SURFACES:
        assert surface.page in source, surface.page
        for route in surface.api:
            assert route in source, route


def test_manifest_tui_tabs_exist_in_dashboard():
    source = (_ROOT / "cli" / "dashboard_tui.py").read_text(encoding="utf-8")
    for surface in surface_manifest.SURFACES:
        if surface.tui_tab:
            assert f'TabPane("{surface.tui_tab}"' in source, surface.tui_tab


def test_manifest_is_serializable_and_unique():
    rows = surface_manifest.manifest()
    keys = [row["key"] for row in rows]
    assert len(keys) == len(set(keys))
    assert surface_manifest.by_key("labs").page == "/loop/labs"
    assert surface_manifest.by_key("missing") is None


def test_manifest_surfaces_expose_gui_tui_and_cli_adapters():
    root = _ROOT
    backend = (root / "lazygui" / "services" / "backend.py").read_text(encoding="utf-8")
    teamserver = (root / "lazygui" / "services" / "teamserver_backend.py").read_text(encoding="utf-8")
    dashboard = (root / "cli" / "dashboard_tui.py").read_text(encoding="utf-8")
    poc = (root / "poc_tui" / "app.py").read_text(encoding="utf-8")
    assert "request_loop_config" in backend and "apply_loop_config" in backend
    assert "request_loop_config" in teamserver
    for surface in surface_manifest.SURFACES:
        if surface.gui:
            assert surface.gui.split(".", 1)[0] in ("skills", "config", "labs", "research", "loops")
        if surface.cli:
            assert surface.cli
    assert "local_llm.model" in dashboard and "llm_metrics.calls" in dashboard
    assert "_model_summary" in poc and "_labs_summary" in poc and "_research_summary" in poc


def test_llm_surface_declares_model_profile_routes():
    surface = surface_manifest.by_key("llm")
    assert surface is not None
    assert "/api/loop/llm/profile" in surface.api
    template = (_ROOT / "templates" / surface.template).read_text(encoding="utf-8")
    assert "/api/loop/llm/profile" in template
    assert "Local Qwen profile" in template
    assert "Runtime metrics" in template
