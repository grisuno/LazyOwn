"""Versioned negative controls resolve by class/id or degrade safely."""

from __future__ import annotations

from modules.loop.negative_controls import choose_control, load_catalog, resolve_control


def test_catalog_loads_and_resolves_template():
    catalog = load_catalog()
    assert catalog["version"] == "2026-12-24"
    result = resolve_control({"finding_class": "sqli", "url": "http://lab/item?id=1"}, catalog)
    assert result is not None
    assert result["id"] == "http_baseline_status"
    assert "http://lab/item?id=1" in result["command"]
    assert result["oracle_measured"] is True


def test_explicit_id_and_missing_placeholder():
    assert resolve_control({"negative_control_id": "http_baseline_status", "url": "http://x"}) is not None
    assert resolve_control({"finding_class": "sqli"}) is None
    assert choose_control({"finding_class": "sqli", "url": "http://x/c"}) != ""
    explicit = {"finding_class": "sqli", "url": "http://x/c", "negative_control": "curl /health"}
    assert choose_control(explicit) == "curl /health"
