"""Versioned catalogue of reusable negative controls for retesting.

Controls are declarative rows with a template command and matching
finding classes. Resolution is fail-open to the legacy per-finding
``negative_control`` command; malformed catalogues degrade to empty.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CATALOG = ROOT / "config" / "negative_controls.json"
_PLACEHOLDER_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def load_catalog(path: Path | str | None = None) -> dict[str, Any]:
    """Load and validate the negative-control catalogue."""
    target = Path(path) if path is not None else DEFAULT_CATALOG
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": 1, "version": "", "controls": []}
    if not isinstance(data, dict) or not isinstance(data.get("controls"), list):
        return {"schema": 1, "version": "", "controls": []}
    controls = []
    for row in data["controls"]:
        if not isinstance(row, dict):
            continue
        control_id = str(row.get("id") or "").strip()
        command = str(row.get("command") or "").strip()
        if not control_id or not command:
            continue
        controls.append(
            {
                "id": control_id,
                "classes": [str(item).lower() for item in row.get("classes", [])],
                "command": command,
                "oracle_measured": bool(row.get("oracle_measured", False)),
                "expected": str(row.get("expected") or ""),
                "version": str(data.get("version") or ""),
            }
        )
    return {"schema": int(data.get("schema", 1)), "version": str(data.get("version") or ""), "controls": controls}


def _render(template: str, values: dict[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(values.get(key, "")) if key in values else match.group(0)

    return _PLACEHOLDER_RE.sub(replace, template)


def resolve_control(
    meta: dict[str, Any],
    catalog: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve the first matching catalogue control for finding metadata.

    Explicit ``negative_control_id`` wins; otherwise matches the finding
    class/technique against declared classes. Returns None when no row
    matches or required template values are unavailable.
    """
    catalog = catalog if catalog is not None else load_catalog()
    controls = catalog.get("controls", []) if isinstance(catalog, dict) else []
    wanted_id = str(meta.get("negative_control_id") or "").strip()
    classes = {str(meta.get("outcome_class") or "").lower(), str(meta.get("finding_class") or "").lower()}
    url = str(meta.get("url") or meta.get("target_url") or "").strip()
    host = str(meta.get("host") or meta.get("target") or "").strip()
    for control in controls:
        if wanted_id and control["id"] != wanted_id:
            continue
        if not wanted_id and not classes.intersection(control.get("classes", [])):
            continue
        template = control["command"]
        if "{url}" in template and not url:
            continue
        command = _render(template, {"url": url, "host": host, "target": host})
        if any(token in command for token in ("{url}", "{host}", "{target}")):
            continue
        return {
            "id": control["id"],
            "command": command,
            "oracle_measured": control["oracle_measured"],
            "version": control["version"],
        }
    return None


def choose_control(meta: dict[str, Any], catalog_path: Path | str | None = None) -> str:
    """Return a concrete control command or the existing meta command."""
    existing = str(meta.get("negative_control") or "").strip()
    if existing:
        return existing
    resolved = resolve_control(meta, load_catalog(catalog_path))
    return str(resolved["command"]) if resolved else ""


__all__ = ["load_catalog", "resolve_control", "choose_control"]
