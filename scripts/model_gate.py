#!/usr/bin/env python3
"""Calibration audit, Platt fitting, SFT export and gate check for local models."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.model_gate import (  # noqa: E402
    DEFAULT_MAX_BRIER,
    DEFAULT_MAX_ECE,
    DEFAULT_MIN_SAMPLES,
    DEFAULT_SEED,
    DEFAULT_VAL_RATIO,
    apply_platt,
    calibration_report,
    evaluate_gate,
    export_preferences,
    export_sft,
    fit_platt,
    load_decision_records,
)


def _write_json(path: str | Path, data: dict) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target


def _records(args: argparse.Namespace) -> list[dict]:
    sources = [Path(item) for item in (args.decisions or []) if str(item).strip()]
    if not sources and getattr(args, "orchestrator", None):
        from modules.model_gate import load_jsonl

        return load_jsonl(args.orchestrator)
    return load_decision_records(sources or None)


def main() -> int:
    parser = argparse.ArgumentParser(description="Local-model calibration gate and SFT exporter")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("audit", "fit", "check", "gate"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--decisions", action="append", default=[])
        cmd.add_argument("--out", default=f"sessions/model/{name}.json")
        cmd.add_argument("--min-samples", type=int, default=DEFAULT_MIN_SAMPLES)
        cmd.add_argument("--max-ece", type=float, default=DEFAULT_MAX_ECE)
        cmd.add_argument("--max-brier", type=float, default=DEFAULT_MAX_BRIER)
        cmd.add_argument("--allow-empty", action="store_true")
    prefs = sub.add_parser("preferences")
    prefs.add_argument("--pairs", default="")
    prefs.add_argument("--out-dir", default="sessions/model/preferences")
    prefs.add_argument("--kind", choices=("dpo", "kto"), default="dpo")
    export = sub.add_parser("export")
    export.add_argument("--decisions", action="append", default=[])
    export.add_argument("--orchestrator", default="")
    export.add_argument("--out-dir", default="sessions/model/sft")
    export.add_argument("--val-ratio", type=float, default=DEFAULT_VAL_RATIO)
    export.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()

    if args.command == "preferences":
        from modules.loop import codemode_lessons
        from modules.model_gate import load_jsonl

        rows = load_jsonl(args.pairs) if args.pairs else codemode_lessons.load_repair_pairs(500)
        manifest = export_preferences(rows, args.out_dir, kind=args.kind)
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0
    if args.command == "export":
        rows = _records(args)
        if args.orchestrator:
            from modules.model_gate import load_jsonl

            rows = rows + load_jsonl(args.orchestrator)
        manifest = export_sft(rows, args.out_dir, val_ratio=args.val_ratio, seed=args.seed)
        print(json.dumps(manifest, indent=2, sort_keys=True))
        return 0
    rows = _records(args)
    report = calibration_report(rows)
    payload: dict = {"schema": "lazyown.model-gate/v1", "kind": args.command, "calibration": report.to_dict()}
    if not rows and not args.allow_empty:
        payload["ok"] = False
        payload["failures"] = ["no decision records found"]
    elif args.command in ("audit",):
        payload["ok"] = True
    else:
        model = fit_platt(rows)
        payload["platt"] = model
        payload["calibrated_mean"] = (
            round(
                sum(apply_platt(float(row.get("confidence", 0.0) or 0.0), model) for row in rows) / len(rows),
                4,
            )
            if rows
            else 0.0
        )
        verdict = evaluate_gate(
            report,
            min_samples=args.min_samples,
            max_ece=args.max_ece,
            max_brier=args.max_brier,
            platt=model,
        )
        payload.update(verdict)
    out = _write_json(args.out, payload)
    print(json.dumps(payload, indent=2, sort_keys=True))
    print(f"wrote {out}", file=sys.stderr)
    return 0 if payload.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
