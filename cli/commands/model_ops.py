"""Model calibration, feedback and optional LoRA export shell commands."""

from __future__ import annotations

import json
import logging
import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from utils import miscellaneous_category, print_error, print_msg, print_succ

_log = logging.getLogger(__name__)


def _flag(args: list[str], name: str, default: str = "") -> str:
    """Return the value following one ``--name`` token."""
    if name not in args:
        return default
    index = args.index(name)
    return args[index + 1] if index + 1 < len(args) else default


class ModelOpsCommandSet(LazyOwnCommandSet):
    """Operate the calibration gate, feedback ledger and preference exports."""

    phase = "orchestration"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_model_gate(self, line):
        """Run the offline calibration gate and export SFT/DPO/KTO datasets.

        Usage:
            model_gate audit [--decisions file]
            model_gate fit|check|gate [--decisions file] [--out file]
            model_gate export [--out-dir dir] [--val-ratio 0.2]
            model_gate preferences [--pairs file] [--out-dir dir] [--kind dpo|kto]

        Decision rows default to ``sessions/llm_decisions.jsonl``; preference
        pairs default to the loop's redacted code-mode repair pairs.
        """
        from modules import model_gate

        args = shlex.split(line.strip()) if line.strip() else []
        action = args[0] if args else "audit"
        decisions = _flag(args, "--decisions")
        rows = model_gate.load_decision_records(decisions or None)
        if action == "export":
            out_dir = _flag(args, "--out-dir", "sessions/model/sft")
            try:
                ratio = float(_flag(args, "--val-ratio", "0.2"))
            except ValueError:
                print_error("--val-ratio expects a number")
                return
            manifest = model_gate.export_sft(rows, out_dir, val_ratio=ratio)
            print_msg(json.dumps(manifest, indent=2, sort_keys=True))
            print_succ(f"SFT dataset exported: {manifest.get('total', 0)} samples -> {out_dir}")
            return
        if action == "preferences":
            from modules.loop import codemode_lessons

            pairs_path = _flag(args, "--pairs")
            pairs = model_gate.load_jsonl(pairs_path) if pairs_path else codemode_lessons.load_repair_pairs(500)
            kind = _flag(args, "--kind", "dpo")
            out_dir = _flag(args, "--out-dir", "sessions/model/preferences")
            try:
                manifest = model_gate.export_preferences(pairs, out_dir, kind=kind)
            except ValueError as exc:
                print_error(str(exc))
                return
            print_msg(json.dumps(manifest, indent=2, sort_keys=True))
            print_succ(f"{kind.upper()} dataset exported: {manifest.get('rows', 0)} rows -> {manifest.get('path')}")
            return
        if action not in ("audit", "fit", "check", "gate"):
            print_error(f"unknown model_gate action: {action}")
            return
        report = model_gate.calibration_report(rows)
        payload: dict = {"schema": model_gate.SCHEMA, "kind": action, "calibration": report.to_dict()}
        if not rows:
            payload["ok"] = False
            payload["failures"] = ["no decision records found"]
        elif action == "audit":
            payload["ok"] = True
        else:
            model = model_gate.fit_platt(rows)
            payload["platt"] = model
            payload.update(model_gate.evaluate_gate(report))
        out = _flag(args, "--out") or f"sessions/model/{action}.json"
        try:
            from modules import model_trust

            if action == "gate":
                payload["trust"] = model_trust.refresh(force=True)
        except Exception as exc:
            _log.debug("model trust refresh failed: %s", exc)
        try:
            from pathlib import Path

            target = Path(out)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except Exception as exc:
            print_error(f"failed to write {out}: {exc}")
        print_msg(json.dumps(payload, indent=2, sort_keys=True))
        if payload.get("ok"):
            print_succ(f"model gate {action}: ok")
        else:
            print_error(f"model gate {action}: failed ({'; '.join(payload.get('failures') or [])})")

    @cmd2.with_category(miscellaneous_category)
    def do_lazy_model_feedback(self, line):
        """Inspect or resolve digest-only LLM call telemetry.

        Usage:
            lazy_model_feedback report [--task T] [--json]
            lazy_model_feedback resolve <task_id> [--success|--failure] [--score 0.0-1.0]
        """
        from modules.loop import model_feedback

        args = shlex.split(line.strip()) if line.strip() else []
        action = args[0] if args else "report"
        if action == "report":
            task = _flag(args, "--task")
            rows = model_feedback.resolved_calls()
            if task:
                rows = [row for row in rows if str(row.get("task_id", "")) == task]
            report = {
                "config": model_feedback._config(),
                "calls": len(rows),
                "resolved": sum(1 for row in rows if row.get("resolved")),
                "members": model_feedback.member_summary(),
            }
            try:
                from modules import model_trust

                report["trust"] = model_trust.refresh()
            except Exception as exc:
                _log.debug("model trust refresh failed: %s", exc)
            print_msg(json.dumps(report, indent=2, sort_keys=True, default=str))
            return
        if action == "resolve":
            positional = [item for item in args[1:] if not item.startswith("--")]
            if not positional:
                print_error("resolve expects a task_id")
                return
            score_raw = _flag(args, "--score")
            try:
                score = float(score_raw) if score_raw else None
            except ValueError:
                print_error("--score expects a number between 0 and 1")
                return
            success = True if "--success" in args else (False if "--failure" in args else None)
            row = model_feedback.resolve_task(positional[0], success=success, score=score)
            if row is None:
                print_error("failed to persist resolution")
                return
            print_succ(f"resolved model feedback for task {positional[0]} (score={row.get('score')})")
            return
        print_error(f"unknown lazy_model_feedback action: {action}")


__all__ = ["ModelOpsCommandSet"]
