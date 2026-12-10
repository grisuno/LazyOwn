"""Read-only reference-corpus analytics.

Priors, calibration and lessons, reference graph and rule rendering, purple
evaluation, planner priors and Q-cell seeding. Mixed into
:class:`cli.commands.reference_corpus.ReferenceCorpusCommandSet`.
"""

from __future__ import annotations

import json
from pathlib import Path

from cli.commands._base import extract_flag
from utils import print_error, print_msg, print_succ, print_warn

_GRAPH_PREVIEW_CHARS = 4000


class ReferenceCorpusQueryMixin:
    """Query and calibration handlers for the ``refcorpus`` dispatcher."""

    def _priors(self, _args: list[str]) -> None:
        from modules import reference_corpus

        root = reference_corpus.reference_root()
        if not root or not root.is_dir():
            print_warn("reference corpus root is not configured or absent")
            return
        events = list(reference_corpus.read_events(root))
        windows = reference_corpus.load_windows(root)
        priors = reference_corpus.aggregate_priors(events, windows)
        destination = root / "derived" / "priors" / "detection.json"
        reference_corpus.write_priors(priors, destination)
        techniques = priors.get("techniques", {})
        print_succ(f"priors written to {destination} ({len(techniques)} techniques, {len(events)} events)")
        try:
            from modules.detection_oracle import _SIGMA_RULES

            gap = reference_corpus.coverage_gap(events, _SIGMA_RULES)
            gap_path = root / "derived" / "priors" / "coverage_gap.json"
            gap_path.write_text(json.dumps(gap, indent=2), encoding="utf-8")
            print_msg(
                f"coverage: observed={gap['observed_techniques']} "
                f"uncovered={len(gap['uncovered'])} unused_rules={len(gap['unused_rules'])}"
            )
        except Exception as exc:
            print_warn(f"coverage report skipped: {exc}")

    def _calibrate(self, _args: list[str]) -> None:
        from modules import reference_corpus
        from modules.detection_feed import get_feed
        from modules.detection_oracle import _SIGMA_RULES, reset_oracle

        root = reference_corpus.reference_root()
        if root is None:
            print_warn("reference corpus root is not configured")
            return
        priors = reference_corpus.load_priors(root)
        if not priors:
            print_warn("no detection priors yet: run `refcorpus priors` first")
            return
        weight = float(reference_corpus.reference_corpus_config().get("calibration_weight", 0.25) or 0.25)
        calibration = reference_corpus.calibration_from_priors(priors, _SIGMA_RULES, weight=weight)
        if not calibration:
            print_warn("no rule matched the observed techniques")
            return
        path = get_feed().write_calibration(calibration)
        reset_oracle()
        print_succ(f"calibrated {len(calibration)} rule(s) at weight {weight:.2f}: {path}")

    def _lessons(self, args: list[str]) -> None:
        from modules import reference_corpus

        task = extract_flag(args, "--task") or ""
        if not task:
            print_error("lessons requires --task <id>")
            return
        root = reference_corpus.reference_root()
        if root is None:
            print_warn("reference corpus root is not configured")
            return
        lessons = reference_corpus.lessons_from_traffic(task)
        written = reference_corpus.append_lessons(root, lessons)
        print_succ(f"{written} new lesson(s) from {task} ({len(lessons)} derived)")

    def _graph(self, args: list[str]) -> None:
        from modules import reference_corpus, reference_graph

        flows = extract_flag(args, "--flows") or ""
        if not flows:
            print_error("graph requires --flows FILE")
            return
        root = reference_corpus.reference_root()
        salt = reference_corpus.local_salt(root) if root else ""
        ranking = reference_graph.rank_flows(Path(flows), salt=salt)
        if root:
            reference_graph.write_crown_jewels(ranking, root / "derived" / "priors" / "crown_jewels.json")
        print_msg(json.dumps(ranking, indent=2)[:_GRAPH_PREVIEW_CHARS])

    def _rules(self, args: list[str]) -> None:
        from modules import defense_eval, reference_corpus

        field = extract_flag(args, "--field") or ""
        expected = extract_flag(args, "--eq") or ""
        if not field or not expected:
            print_error("rules requires --field F --eq V")
            return
        rule = reference_corpus.rule_from_field(field, expected)
        try:
            defense_eval.parse_rule(rule)
        except Exception as exc:
            print_error(f"invalid rule: {exc}")
            return
        print_msg(rule)

    def _purple(self, args: list[str]) -> None:
        from modules import defense_eval, reference_corpus

        rule = extract_flag(args, "--rule") or ""
        if not rule:
            print_error("purple requires --rule FILE")
            return
        target = extract_flag(args, "--target") or ""
        control = extract_flag(args, "--control") or ""
        root = reference_corpus.reference_root()
        if root is not None and (not target or not control):
            scratch = root / "derived" / "purple"
            if not target:
                target = str(scratch / "target.jsonl")
                written = reference_corpus.export_window(root, Path(target), attack=True)
                print_msg(f"target window exported: {written} events")
            if not control:
                control = str(scratch / "control.jsonl")
                written = reference_corpus.export_window(root, Path(control), attack=False)
                print_msg(f"control window exported: {written} events")
        if not target or not control:
            print_error("purple requires --target FILE --control FILE when no corpus is configured")
            return
        try:
            rule_text = Path(rule).read_text(encoding="utf-8")
            target_text = Path(target).read_text(encoding="utf-8")
            control_text = Path(control).read_text(encoding="utf-8")
            result = defense_eval.evaluate_rule(rule_text, target_text, control_text)
        except Exception as exc:
            print_error(f"purple evaluation failed: {exc}")
            return
        print_msg(json.dumps(result.to_dict(), indent=2))

    def _planner_priors(self, args: list[str]) -> None:
        from modules import reference_corpus

        replay = extract_flag(args, "--replay") or ""
        verb_priors = extract_flag(args, "--verb-priors") or ""
        if replay:
            priors = reference_corpus.planner_priors_from_replay(Path(replay))
        elif verb_priors:
            priors = reference_corpus.planner_priors_from_verb_priors(Path(verb_priors))
        else:
            print_error("planner-priors requires --replay FILE or --verb-priors FILE")
            return
        if not priors.get("classes"):
            print_warn("no commands in the replay file")
            return
        out = extract_flag(args, "--out") or ""
        if out:
            path = Path(out)
        else:
            root = reference_corpus.reference_root()
            if root is None:
                print_msg(json.dumps(priors, indent=2))
                return
            path = root / "derived" / "priors" / "tool_class_yields.json"
        reference_corpus.write_planner_priors(priors, path)
        print_succ(f"planner priors written to {path}: {priors['classes']}")

    def _seed(self, _args: list[str]) -> None:
        from modules.loop_ai_bridge import seed_planner_priors

        seeded = seed_planner_priors()
        if seeded:
            print_succ(f"seeded {seeded} planner Q-cell(s) from local priors")
        else:
            print_warn("no local priors to seed (write them with `refcorpus planner-priors`)")
