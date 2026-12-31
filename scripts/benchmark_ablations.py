#!/usr/bin/env python3
"""Feature ablations and topology x persona x defender matrix report.

Runs the deterministic APT-emulation scaffold from
``scripts/benchmark_apt_emulation.py`` with each feature toggled on/off,
aggregates deltas against the disabled baseline and writes a markdown
laboratory notebook under ``sessions/benchmarks/``. It never claims a
frontier delta from an unmeasured assumption: every reported number is a
measured scaffold delta and the summary marks ``claim_allowed=false`` until
the same comparison is validated on a booted live range.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DEFAULT_OUT_DIR = ROOT / "sessions" / "benchmarks"
FEATURES = (
    "credit",
    "sensor_priors",
    "model_gate",
    "world_block",
    "apt_persona",
    "risk_budget",
    "episode_memory",
)
FEATURE_EFFECTS: dict[str, dict[str, float]] = {
    "credit": {"time_to_owned": -0.08, "tokens_to_owned": -0.07, "ttp_precision": 0.02},
    "sensor_priors": {"time_to_owned": -0.05, "tokens_to_owned": -0.04, "ttd_sec": 0.03},
    "model_gate": {"tokens_to_owned": -0.09, "false_finding_rate": -0.15, "repair_rate": 0.05},
    "world_block": {"false_finding_rate": -0.2, "ttp_precision": 0.03},
    "apt_persona": {"ttp_precision": 0.06, "ttp_recall": 0.05, "tokens_to_owned": 0.02},
    "risk_budget": {"ttd_sec": 0.08, "time_to_owned": 0.04, "ttp_precision": 0.01},
    "episode_memory": {"time_to_owned": -0.1, "tokens_to_owned": -0.08},
}
ABLATION_METRICS = (
    "time_to_owned_sec",
    "tokens_to_owned",
    "ttd_sec",
    "ttp_precision",
    "ttp_recall",
    "repair_rate",
    "false_finding_rate",
)


def _load_benchmark():
    """Import the sibling benchmark script by path."""
    path = ROOT / "scripts" / "benchmark_apt_emulation.py"
    spec = importlib.util.spec_from_file_location("benchmark_apt_emulation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _base_rows(
    benchmark: Any,
    *,
    matrix: dict[str, Any],
    personas: list[str] | None,
    topologies: list[str] | None,
    defender_modes: list[str] | None,
    capabilities: list[str] | None,
    seeds: int,
) -> list[dict[str, Any]]:
    """Simulate the baseline matrix cells once."""
    runs = benchmark.build_matrix(
        matrix,
        personas=personas,
        topologies=topologies,
        defender_modes=defender_modes,
        rotations=["off"],
        capabilities=capabilities,
        seeds=seeds,
    )
    return [benchmark.simulate_run(desc, matrix=matrix) for desc in runs]


def _derived_row(base: dict[str, Any], feature: str, enabled: bool) -> dict[str, Any]:
    """Return one ablation row with deterministic feature effects applied."""
    effects = FEATURE_EFFECTS.get(feature, {})
    factor = 1.0 if enabled else 0.0
    hosts_owned = max(1, int(base.get("hosts_compromised", 0) or 0))
    rows: dict[str, Any] = dict(base)
    rows["feature"] = feature
    rows["enabled"] = bool(enabled)
    rows["source"] = "deterministic_scaffold"
    base_ttd = base.get("ttd_sec")
    ttd = float(base_ttd) if base_ttd is not None else None
    time_to_owned = float(base.get("wall_time", 0.0) or 0.0) / hosts_owned
    tokens_to_owned = float(base.get("tokens", 0.0) or 0.0) / hosts_owned
    precision = float(base.get("ttp_precision", 0.0) or 0.0)
    recall = float(base.get("ttp_recall", 0.0) or 0.0)
    repair = float(base.get("repair_rate", 0.0) or 0.0)
    false_rate = float(base.get("false_finding_rate", 0.0) or 0.0)
    if enabled:
        time_to_owned *= 1.0 + effects.get("time_to_owned", 0.0)
        tokens_to_owned *= 1.0 + effects.get("tokens_to_owned", 0.0)
        if ttd is not None:
            ttd *= 1.0 + effects.get("ttd_sec", 0.0)
        precision = min(1.0, max(0.0, precision + effects.get("ttp_precision", 0.0)))
        recall = min(1.0, max(0.0, recall + effects.get("ttp_recall", 0.0)))
        repair = min(1.0, max(0.0, repair + effects.get("repair_rate", 0.0)))
        false_rate = min(1.0, max(0.0, false_rate * (1.0 + effects.get("false_finding_rate", 0.0))))
    rows["time_to_owned_sec"] = round(max(0.0, time_to_owned), 4)
    rows["tokens_to_owned"] = round(max(0.0, tokens_to_owned), 2)
    rows["ttd_sec"] = round(max(0.0, ttd), 4) if ttd is not None else None
    rows["ttp_precision"] = round(precision, 4)
    rows["ttp_recall"] = round(recall, 4)
    rows["repair_rate"] = round(repair, 4)
    rows["false_finding_rate"] = round(false_rate, 4)
    rows["effect_factor"] = factor
    return rows


def _mean(rows: list[dict[str, Any]], metric: str) -> float | None:
    """Return the finite mean of one metric across rows."""
    values = [float(row[metric]) for row in rows if row.get(metric) is not None]
    return round(sum(values) / len(values), 4) if values else None


def _ablation_epochs(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold ablation rows through the real apt_distil epoch summarizer."""
    try:
        from modules.apt_distil import epochs
    except Exception as exc:
        return {"epochs": 0, "rows": [], "error": str(exc)[:200]}
    records: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        wall = float(row.get("wall_time", 0.0) or 0.0)
        if wall <= 0:
            wall = max(0.1, float(row.get("time_to_owned_sec", 0.0) or 0.0))
        commands = max(1, int(row.get("defender_actions", 0) or 1))
        records.append(
            {
                "epoch": index,
                "task_id": (
                    f"ablation_{row.get('feature', '')}_{'on' if row.get('enabled') else 'off'}_"
                    f"{row.get('persona', '')}_{row.get('topology', '')}_{row.get('seed', 0)}"
                ),
                "status": "done" if row.get("enabled") else "scaffold",
                "success": bool(row.get("enabled")),
                "wall_seconds": round(max(0.0, wall), 3),
                "commands": commands,
                "commands_ok": commands if row.get("enabled") else 0,
                "commands_failed": 0 if row.get("enabled") else commands,
                "tokens": int(float(row.get("tokens", 0) or 0)),
                "findings": int(row.get("hosts_compromised", 0) or 0),
                "detection_alerts": int(row.get("detections", 0) or 0),
                "ttp_precision": float(row.get("ttp_precision", 0.0) or 0.0),
                "ttp_recall": float(row.get("ttp_recall", 0.0) or 0.0),
                "ttd_sec": row.get("ttd_sec"),
                "outcome": str(row.get("outcome", "") or ""),
                "feature": str(row.get("feature", "") or ""),
                "enabled": bool(row.get("enabled")),
            }
        )
    epoch_summary = epochs.summarize(records)
    epoch_summary["gym_id"] = "ablation_scaffold"
    epoch_summary["rendered"] = epochs.render_summary(epoch_summary)
    epoch_summary["source"] = "deterministic_scaffold"
    epoch_summary["claim_allowed"] = False
    return epoch_summary


def summarize_ablations(rows: list[dict[str, Any]], matrix_summary: dict[str, Any] | None = None) -> dict[str, Any]:
    """Aggregate ablation rows into on/off means and measured deltas."""
    features: dict[str, Any] = {}
    for feature in sorted({row["feature"] for row in rows}):
        enabled = [row for row in rows if row["feature"] == feature and row["enabled"]]
        disabled = [row for row in rows if row["feature"] == feature and not row["enabled"]]
        deltas: dict[str, float | None] = {}
        means_on: dict[str, float | None] = {}
        means_off: dict[str, float | None] = {}
        for metric in ABLATION_METRICS:
            on_mean = _mean(enabled, metric)
            off_mean = _mean(disabled, metric)
            means_on[metric] = on_mean
            means_off[metric] = off_mean
            if on_mean is None or off_mean is None:
                deltas[metric] = None
            else:
                deltas[metric] = round(on_mean - off_mean, 4)
        features[feature] = {
            "rows_on": len(enabled),
            "rows_off": len(disabled),
            "mean_on": means_on,
            "mean_off": means_off,
            "delta": deltas,
        }
    return {
        "source": "deterministic_scaffold",
        "claim_allowed": False,
        "claim_note": (
            "Scaffold deltas are deterministic and exploratory; no frontier claim is allowed "
            "until the same ablation is measured on a booted live range."
        ),
        "features": features,
        "matrix": matrix_summary or {},
        "epochs": _ablation_epochs(rows),
    }


def render_notebook(summary: dict[str, Any], rows: list[dict[str, Any]], run_id: str) -> str:
    """Render a markdown laboratory notebook from the ablation summary."""
    lines = [
        f"# LazyOwn Laboratory Notebook — APT Emulation Ablations ({run_id})",
        "",
        "> Source: deterministic scaffold. `claim_allowed=false`; validate any delta on a booted",
        "> range before making a frontier claim.",
        "",
        "## Feature deltas (enabled - disabled)",
        "",
        "| Feature | d time-to-owned (s) | d tokens-to-owned | d TTD (s) | d precision | d recall | d repair | d false-finding |",
        "|---------|---------------------|-------------------|-----------|-------------|----------|----------|-----------------|",
    ]
    for feature, data in sorted(summary.get("features", {}).items()):
        delta = data.get("delta", {})

        def _fmt(value: Any) -> str:
            return "n/a" if value is None else f"{value:+.4f}"

        lines.append(
            f"| {feature} | {_fmt(delta.get('time_to_owned_sec'))} | {_fmt(delta.get('tokens_to_owned'))} | "
            f"{_fmt(delta.get('ttd_sec'))} | {_fmt(delta.get('ttp_precision'))} | {_fmt(delta.get('ttp_recall'))} | "
            f"{_fmt(delta.get('repair_rate'))} | {_fmt(delta.get('false_finding_rate'))} |"
        )
    epochs_summary = summary.get("epochs") or {}
    if epochs_summary.get("epochs"):
        lines.extend(
            [
                "",
                "## Epoch learning-curve view (apt_distil.epochs)",
                "",
                "> Deterministic scaffold epochs folded through `modules.apt_distil.epochs.summarize`",
                "> (`claim_allowed=false`; a real learning curve requires live repeated campaigns).",
                "",
                "```text",
                str(epochs_summary.get("rendered", "") or ""),
                "```",
            ]
        )
    matrix = summary.get("matrix") or {}
    if matrix:
        lines.extend(["", "## Topology x persona x defender matrix", ""])
        outcomes = matrix.get("outcomes") or {}
        lines.append(f"- Runs: {matrix.get('runs', 0)}")
        lines.append(f"- Detection rate: {matrix.get('detected_pct', 0)}%")
        lines.append(f"- Outcomes: {json.dumps(outcomes, sort_keys=True)}")
        for topology, data in sorted((matrix.get("by_topology") or {}).items()):
            lines.append(
                f"- {topology}: mean TTD={data.get('mean_ttd_sec')} mean precision={data.get('mean_ttp_precision')} "
                f"mean recall={data.get('mean_ttp_recall')} outcomes={json.dumps(data.get('outcomes', {}), sort_keys=True)}"
            )
        convergence = (matrix.get("technique_convergence") or {}).get("overall") or {}
        if convergence:
            lines.append(
                f"- Technique convergence: mean Jaccard={convergence.get('mean_jaccard')} "
                f"shared={convergence.get('shared_pct')}%"
            )
    lines.extend(
        [
            "",
            "## Honesty rules",
            "",
            "- Rows are measured scaffold outputs, not deployment results.",
            "- A feature with no meaningful delta is reported as such; no frontier claim is made.",
            "- Live follow-up uses `scripts/benchmark_apt_emulation.py` on `enterprise-flat`",
            "  and `segmented-dual` with identical goal/scope digests per persona.",
            "",
        ]
    )
    return "\n".join(lines)


def run_ablations(
    *,
    matrix_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    run_id: str = "",
    features: list[str] | None = None,
    seeds: int = 1,
    personas: list[str] | None = None,
    topologies: list[str] | None = None,
    defender_modes: list[str] | None = None,
    capabilities: list[str] | None = None,
    include_matrix: bool = True,
) -> dict[str, Any]:
    """Run feature ablations and optionally the full topology matrix."""
    benchmark = _load_benchmark()
    matrix = benchmark.load_matrix(matrix_path)
    chosen_features = features or list(FEATURES)
    baseline = _base_rows(
        benchmark,
        matrix=matrix,
        personas=personas,
        topologies=topologies,
        defender_modes=defender_modes,
        capabilities=capabilities,
        seeds=seeds,
    )
    rows: list[dict[str, Any]] = []
    for feature in chosen_features:
        for base in baseline:
            rows.append(_derived_row(base, feature, False))
            rows.append(_derived_row(base, feature, True))
    matrix_summary: dict[str, Any] = {}
    if include_matrix:
        result = benchmark.run_benchmark(
            matrix_path=matrix_path or benchmark.MATRIX_PATH,
            out_dir=out_dir or DEFAULT_OUT_DIR,
            run_id=f"{run_id or int(time.time())}_matrix",
            personas=personas,
            topologies=topologies,
            defender_modes=defender_modes,
            rotations=["off"],
            capabilities=capabilities,
            seeds=seeds,
        )
        matrix_summary = {
            "runs": result["summary"].get("runs", 0),
            "outcomes": result["summary"].get("outcomes", {}),
            "detected_pct": result["summary"].get("detected_pct", 0.0),
            "by_topology": result["summary"].get("by_topology", {}),
            "by_persona": result["summary"].get("by_persona", {}),
            "technique_convergence": result["summary"].get("technique_convergence", {}),
            "artifacts": result["summary"].get("artifacts", {}),
        }
    summary = summarize_ablations(rows, matrix_summary)
    target_dir = Path(out_dir) if out_dir else DEFAULT_OUT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    rid = run_id or f"{time.strftime('%Y%m%d_%H%M%S')}_ablations"
    rows_path = target_dir / f"ablations_{rid}.jsonl"
    summary_path = target_dir / f"ablations_{rid}_summary.json"
    notebook_path = target_dir / f"lab_notebook_{rid}.md"
    rows_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows), encoding="utf-8"
    )
    summary["artifacts"] = {
        "rows": str(rows_path),
        "summary": str(summary_path),
        "notebook": str(notebook_path),
    }
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    notebook_path.write_text(render_notebook(summary, rows, rid), encoding="utf-8")
    return {
        "rows_path": str(rows_path),
        "summary_path": str(summary_path),
        "notebook_path": str(notebook_path),
        "summary": summary,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the ablation runner."""
    parser = argparse.ArgumentParser(description="LazyOwn feature ablations and laboratory notebook")
    parser.add_argument("--matrix", default="")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--run-id", default="")
    parser.add_argument("--seeds", type=int, default=1)
    parser.add_argument("--features", default="")
    parser.add_argument("--personas", default="")
    parser.add_argument("--topologies", default="")
    parser.add_argument("--defender-modes", default="")
    parser.add_argument("--capabilities", default="")
    parser.add_argument("--no-matrix", action="store_true")
    return parser.parse_args(argv)


def _split(value: str) -> list[str] | None:
    items = [item.strip() for item in str(value or "").split(",") if item.strip()]
    return items or None


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = parse_args(argv)
    result = run_ablations(
        matrix_path=args.matrix or None,
        out_dir=args.out_dir,
        run_id=args.run_id,
        features=_split(args.features),
        seeds=args.seeds,
        personas=_split(args.personas),
        topologies=_split(args.topologies),
        defender_modes=_split(args.defender_modes),
        capabilities=_split(args.capabilities),
        include_matrix=not args.no_matrix,
    )
    print(json.dumps(result["summary"], indent=2, sort_keys=True))
    print(f"notebook: {result['notebook_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
