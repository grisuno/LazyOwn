"""Measured auto_pwn coverage matrix against gym runs.

Rows are gym vectors (from ``sessions/ctf/matrix_run.json`` records) and
columns are the atomic bridge precondition/postcondition facets derived
from each exploit spec. Missing captures stay visible as gaps instead of
being reported as partial coverage.
"""

from __future__ import annotations

from typing import Any


def _preconditions(spec: Any) -> list[str]:
    items: list[str] = []
    if getattr(spec, "requires_binaries", None):
        items.extend(f"binary:{name}" for name in spec.requires_binaries)
    if getattr(spec, "probe_only", False):
        items.append("probe_only")
    if getattr(spec, "platforms", None):
        items.extend(f"platform:{name}" for name in spec.platforms)
    if getattr(spec, "services", None):
        items.extend(f"service:{name}" for name in spec.services)
    if getattr(spec, "products", None):
        items.extend(f"product:{name}" for name in spec.products)
    if not items:
        items.append("commands_present" if getattr(spec, "commands", None) else "no_spec")
    return sorted(set(items))


def _postconditions(spec: Any) -> list[str]:
    items: list[str] = []
    if getattr(spec, "shell_indicators", None):
        items.extend(f"shell:{name}" for name in spec.shell_indicators[:3])
    if getattr(spec, "has_exec", False):
        items.append("exec_trigger_or_session")
    if getattr(spec, "success_artifact", ""):
        items.append(f"artifact:{spec.success_artifact}")
    if not items:
        items.append("no_declared_postcondition")
    return sorted(set(items))


def build_matrix(
    runs: list[dict[str, Any]],
    specs: dict[str, Any] | None = None,
    catalogue_get=None,
) -> dict[str, Any]:
    """Build the per-vector coverage matrix.

    Args:
        runs: Matrix run records (``vuln_id``, ``chain_name``, ``status``,
            ``capture``, ``steps``).
        specs: Optional exploit specs keyed by id.
        catalogue_get: Optional callable resolving a vuln id to catalogue
            metadata (used to find the associated exploit id).

    Returns:
        Summary dict with ``rows``, ``gaps`` and per-facet counts.
    """
    specs = specs or {}
    rows: list[dict[str, Any]] = []
    for run in runs:
        vuln_id = str(run.get("vuln_id") or run.get("id") or "")
        if not vuln_id:
            continue
        meta = catalogue_get(vuln_id) if callable(catalogue_get) else {}
        exploit_id = str((meta or {}).get("exploit") or run.get("exploit") or "")
        spec = specs.get(exploit_id) or specs.get(vuln_id)
        captured = str(run.get("capture") or "") == "captured"
        rows.append(
            {
                "vuln_id": vuln_id,
                "chain_name": str(run.get("chain_name") or ""),
                "exploit_id": exploit_id,
                "status": str(run.get("status") or "unknown"),
                "capture": str(run.get("capture") or "missing"),
                "captured": captured,
                "preconditions": _preconditions(spec) if spec is not None else ["unmapped_spec"],
                "postconditions": _postconditions(spec) if spec is not None else ["unmapped_spec"],
            }
        )
    gaps = [
        row["vuln_id"]
        for row in rows
        if not row["captured"] or row["status"] != "ok" or "unmapped_spec" in row["preconditions"]
    ]
    covered = sum(1 for row in rows if row["captured"] and row["status"] == "ok")
    return {
        "schema": 1,
        "total": len(rows),
        "covered": covered,
        "coverage_ratio": round(covered / len(rows), 4) if rows else 0.0,
        "gaps": gaps,
        "rows": rows,
    }


def build_from_sessions(
    sessions_dir: str | Any | None = None,
    specs: dict[str, Any] | None = None,
    catalogue_get=None,
) -> dict[str, Any]:
    """Load the persisted gym matrix and build the measured coverage report."""
    from modules.gym_matrix_runner import load_matrix

    runs = list((load_matrix(sessions_dir) or {}).get("runs", []))
    if specs is None:
        try:
            from modules.atomic_exploit_bridge import load_all

            specs = load_all()
        except Exception:
            specs = {}
    if not callable(catalogue_get):
        try:
            from modules import metasploitable_gym

            catalogue_get = metasploitable_gym.get
        except Exception:
            catalogue_get = None
    return build_matrix(runs, specs=specs, catalogue_get=catalogue_get)


def render_matrix(matrix: dict[str, Any]) -> str:
    """Render a compact text matrix for operators."""
    lines = [
        f"auto_pwn coverage: {matrix.get('covered', 0)}/{matrix.get('total', 0)} "
        f"({matrix.get('coverage_ratio', 0.0):.0%})",
        "vuln_id | status | capture | preconditions | postconditions",
    ]
    for row in matrix.get("rows", []):
        lines.append(
            " | ".join(
                [
                    row["vuln_id"],
                    row["status"],
                    row["capture"],
                    ",".join(row["preconditions"]),
                    ",".join(row["postconditions"]),
                ]
            )
        )
    return "\n".join(lines)


__all__ = ["build_matrix", "build_from_sessions", "render_matrix"]
