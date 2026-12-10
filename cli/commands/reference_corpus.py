"""Reference-corpus operator commands.

Every subcommand is local-only: it reads or writes the corpus root resolved
from the existing heavy-asset storage configuration and never touches a
target. Durable artefacts stay on the external root; only rebuildable
caches may be written under ``sessions/reference-corpus``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

import cmd2

from cli.commands._base import LazyOwnCommandSet, extract_flag
from utils import miscellaneous_category, print_error, print_msg, print_succ, print_warn

_USAGE = (
    "refcorpus status | selfcheck | fetch --repo ID --include PATTERN [--include ...] [--ingest] "
    "| ingest | priors | calibrate | metrics --task T [--out PATH] [--local-cache] "
    "| replay-index --task T [--out FILE] | planner-priors --replay FILE [--out PATH] "
    "| seed | lessons --task T | distill --task T [--out DIR] | distill-reference [--name N] "
    "| chains --transcript FILE --map FILE "
    "| bench --replay FILE [--rounds N] [--max-intents N] | purple --rule FILE [--target FILE] "
    "[--control FILE] | rules --field F --eq V | graph --flows FILE | azure-assets | label --job NAME "
    "[--limit N] | pipeline [--jobs a,b]"
)
_LOCAL_CACHE_DIR = Path(__file__).resolve().parents[2] / "sessions" / "reference-corpus"
_DEFAULT_LABEL_JOBS = "technique,lessons"
_GRAPH_PREVIEW_CHARS = 4000


class ReferenceCorpusCommandSet(LazyOwnCommandSet):
    """Expose the local reference corpus pipeline to the operator."""

    phase = "recon"
    category = miscellaneous_category

    @cmd2.with_category(miscellaneous_category)
    def do_refcorpus(self, line):
        """Ingest, calibrate and benchmark against the local reference corpus.

        Usage:
            refcorpus status
            refcorpus selfcheck
            refcorpus fetch --repo ID --include PATTERN [--include ...] [--ingest]
            refcorpus ingest
            refcorpus priors
            refcorpus calibrate
            refcorpus metrics --task T [--out PATH] [--local-cache]
            refcorpus replay-index --task T [--out FILE]
            refcorpus planner-priors --replay FILE [--out PATH]
            refcorpus seed
            refcorpus lessons --task T
            refcorpus distill --task T [--out DIR]
            refcorpus distill-reference [--name N]
            refcorpus chains --transcript FILE --map FILE
            refcorpus bench --replay FILE [--rounds N] [--max-intents N]
            refcorpus purple --rule FILE [--target FILE] [--control FILE]
            refcorpus rules --field F --eq V
            refcorpus graph --flows FILE
            refcorpus azure-assets
            refcorpus label --job NAME [--limit N]
            refcorpus pipeline [--jobs a,b]

        The corpus lives under the configured gym storage root and never in
        the repository. Durable output stays there; ``--local-cache`` writes
        only rebuildable files under sessions/reference-corpus.

        Args:
            line: Subcommand and its options.

        Returns:
            None.
        """
        try:
            args = shlex.split(line.strip()) if line.strip() else []
        except ValueError as exc:
            print_error(f"refcorpus: {exc}")
            return
        if not args:
            print_msg(_USAGE)
            return
        action = args[0]
        handlers = {
            "status": self._status,
            "selfcheck": self._selfcheck,
            "fetch": self._fetch,
            "ingest": self._ingest,
            "priors": self._priors,
            "calibrate": self._calibrate,
            "metrics": self._metrics,
            "replay-index": self._replay_index,
            "planner-priors": self._planner_priors,
            "seed": self._seed,
            "lessons": self._lessons,
            "distill": self._distill,
            "distill-reference": self._distill_reference,
            "chains": self._chains,
            "bench": self._bench,
            "purple": self._purple,
            "rules": self._rules,
            "graph": self._graph,
            "azure-assets": self._azure_assets,
            "label": self._label,
            "pipeline": self._pipeline,
        }
        handler = handlers.get(action)
        if handler is None:
            print_error(f"unknown refcorpus action: {action}")
            print_msg(_USAGE)
            return
        handler(args[1:])

    def _status(self, _args: list[str]) -> None:
        from modules import reference_corpus

        data = reference_corpus.status()
        print_msg(f"root: {data.get('root') or '(disabled)'}")
        if not data.get("enabled"):
            print_warn("reference corpus disabled by configuration")
            return
        print_msg(f"ready: {data.get('ready')}  raw files: {data.get('raw_files', 0)}  events: {data.get('events', 0)}")
        mappings = data.get("mappings", {})
        print_msg(
            f"mappings: sensors={mappings.get('sensors')} techniques={mappings.get('techniques')} "
            f"windows={data.get('windows', 0)} priors={data.get('priors')}"
        )

    def _selfcheck(self, _args: list[str]) -> None:
        from modules import (
            chain_registry,
            detection_feed,
            detection_oracle,
            lazy_fallback,
            local_llm_batch,
            local_llm_gate,
            loop_guardrails,
            orchestrator_config,
            reference_corpus,
            replay_harness,
        )

        checks: list[tuple[str, bool, str]] = []

        def check(name: str, fn) -> None:
            try:
                checks.append((name, True, str(fn())))
            except Exception as exc:
                checks.append((name, False, str(exc)))

        def _root() -> str:
            root = reference_corpus.reference_root()
            if root is None:
                return "disabled"
            return f"{root} ({'ready' if root.is_dir() else 'absent'})"

        def _profile() -> str:
            profile = orchestrator_config.profile_config("reference-bench")
            workers = profile.get("limits", {}).get("workers")
            stages = profile.get("stages", {})
            if workers != 1 or stages.get("enrich", {}).get("enabled") is not False:
                raise ValueError("reference-bench profile is not isolated")
            return f"workers={workers} enrich=off"

        def _replay() -> str:
            index = replay_harness.RecordedCommandIndex(
                [replay_harness.RecordedResult("id", "uid=0(root)")]
            )
            executor = replay_harness.RecordedExecutor(index)
            if executor("id") != "uid=0(root)" or executor("rm -rf /") != executor.MISS_OUTPUT:
                raise ValueError("recorded executor mismatch")
            return executor.stats()

        def _metrics() -> str:
            data = replay_harness.collect_metrics("__selfcheck__").to_dict()
            return f"schema={data['schema']}"

        def _oracle() -> str:
            probability = detection_oracle.get_oracle().probability(
                "mimikatz", "sekurlsa::logonpasswords", "credential"
            )
            if probability <= 0:
                raise ValueError("oracle returned zero")
            return f"p={probability:.2f}"

        def _guardrails() -> str:
            limiter = loop_guardrails.SprayBurstLimiter(max_attempts=1, window_sec=60)
            key = limiter.key_for("hydra 10.0.0.5")
            limiter.record(key)
            decision = limiter.check(key)[0]
            budget = loop_guardrails.DetectionPressureBudget(0.5)
            budget.charge(0.6)
            if decision != "throttle" or not budget.over():
                raise ValueError("guardrail primitives mismatch")
            return "limiter=throttle budget=over"

        def _gate() -> str:
            gate = local_llm_gate.shared_gate()
            return f"slots={gate.slots}"

        def _chains() -> str:
            dirs = chain_registry.chain_dirs()
            if dirs[0] != chain_registry.CHAINS_DIR:
                raise ValueError("primary chain dir is not first")
            return f"dirs={len(dirs)}"

        check("command", lambda: "do_refcorpus registered" if hasattr(self, "do_refcorpus") else "missing")
        check("reference_root", _root)
        check("reference_config", lambda: sorted(reference_corpus.reference_corpus_config()))
        check("metrics", _metrics)
        check("replay", _replay)
        check("bench_profile", _profile)
        check("detection_oracle", _oracle)
        check("detection_feed", lambda: f"calibrated={len(detection_feed.get_feed().calibration())}")
        check("fallback_overlay", lambda: f"path={lazy_fallback.overlay_path()}")
        check("chain_dirs", _chains)
        check("guardrails", _guardrails)
        check("local_llm_gate", _gate)
        check("local_llm_config", lambda: orchestrator_config.local_llm_config())
        check("batch_jobs", lambda: "technique" if local_llm_batch.batch_job("technique") else "missing")

        failed = 0
        for name, ok, detail in checks:
            if ok:
                print_succ(f"{name}: {detail}")
            else:
                failed += 1
                print_error(f"{name}: {detail}")
        if failed:
            print_warn(f"{failed} check(s) failed")
        else:
            print_succ(f"all {len(checks)} checks passed")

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

    def _distill(self, args: list[str]) -> None:
        from modules import campaign_distill, reference_corpus

        task = extract_flag(args, "--task") or ""
        if not task:
            print_error("distill requires --task <id>")
            return
        root = reference_corpus.reference_root()
        if root is None:
            print_warn("reference corpus root is not configured")
            return
        out = extract_flag(args, "--out") or str(root / "derived" / "campaigns" / task)
        bundle = campaign_distill.distill_campaign(task, out)
        if bundle.chain_path:
            print_succ(f"chain: {bundle.chain_path}")
        if bundle.playbook_path:
            print_succ(f"playbook: {bundle.playbook_path}")
        if bundle.addon_path:
            print_succ(f"addon: {bundle.addon_path}")
        if bundle.manifest_path:
            print_succ(f"verb manifest: {bundle.manifest_path}")
        print_msg(f"verbs: {', '.join(bundle.verbs) or '(none)'}")
        for error in bundle.errors:
            print_warn(error)

    def _distill_reference(self, args: list[str]) -> None:
        from modules import campaign_distill, reference_corpus

        root = reference_corpus.reference_root()
        if root is None:
            print_warn("reference corpus root is not configured")
            return
        name = extract_flag(args, "--name") or "reference"
        bundle = campaign_distill.distill_reference(root, name=name)
        if bundle.sequence_path:
            print_succ(f"sequence: {bundle.sequence_path}")
        if bundle.playbook_path:
            print_succ(f"playbook: {bundle.playbook_path}")
        if bundle.addon_path:
            print_succ(f"addon: {bundle.addon_path}")
        print_msg(f"techniques: {', '.join(bundle.techniques) or '(none)'}")
        for error in bundle.errors:
            print_warn(error)

    def _replay_index(self, args: list[str]) -> None:
        from modules import reference_corpus
        from modules.chain_distill import locate_traces

        task = extract_flag(args, "--task") or ""
        if not task:
            print_error("replay-index requires --task <id>")
            return
        _exp, traffic = locate_traces(task)
        if traffic is None or not Path(traffic).is_file():
            print_warn(f"no traffic trace found for task {task}")
            return
        out = extract_flag(args, "--out") or ""
        if out:
            destination = Path(out)
        else:
            root = reference_corpus.reference_root()
            if root is None:
                print_warn("reference corpus root is not configured")
                return
            destination = root / "derived" / "bench" / f"replay_{task}.jsonl"
        destination.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        from modules.replay_harness import SAFE_OUTPUT_CHARS

        with destination.open("w", encoding="utf-8") as handle:
            for line in reference_corpus.iter_raw_lines(Path(traffic)):
                text = line.strip()
                if not text:
                    continue
                try:
                    row = json.loads(text)
                except json.JSONDecodeError:
                    continue
                command = str(row.get("command", "") or "")
                output = str(row.get("output", "") or "")
                if not command or not output:
                    continue
                secrets = reference_corpus.command_secrets(command)
                safe_command = reference_corpus.redact_values(command, secrets)
                safe_output = reference_corpus.redact_values(reference_corpus.mask_secrets(output), secrets)
                handle.write(
                    json.dumps(
                        {
                            "command": safe_command,
                            "output": safe_output[:SAFE_OUTPUT_CHARS],
                            "ts": float(row.get("ts", 0.0) or 0.0),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                written += 1
        print_succ(f"replay index written to {destination} ({written} commands)")

    @staticmethod
    def _all_flags(args: list[str], flag: str) -> list[str]:
        return [args[index + 1] for index, token in enumerate(args[:-1]) if token == flag]

    def _fetch(self, args: list[str]) -> None:
        from modules import reference_corpus

        repo = extract_flag(args, "--repo") or os.environ.get("LAZYOWN_REFERENCE_REPO", "")
        includes = self._all_flags(args, "--include")
        token = os.environ.get("HF_TOKEN", "") or os.environ.get("HUGGING_FACE_HUB_TOKEN", "")
        result = reference_corpus.fetch_remote(
            repo,
            includes,
            token=token,
            ingest_after="--ingest" in args,
        )
        if not result.get("ok"):
            message = f"fetch failed: {result.get('error', 'unknown error')}"
            if result.get("gated"):
                print_warn(message)
            else:
                print_error(message)
            return
        checksums = result.get("checksums", {})
        print_succ(f"downloaded to {result.get('root')}")
        print_msg(
            f"checksums: checked={checksums.get('checked', 0)} ok={checksums.get('ok', 0)} "
            f"bad={checksums.get('bad', 0)} missing={checksums.get('missing', 0)}"
        )
        if result.get("ingest"):
            print_msg(f"ingest: {result['ingest']}")

    def _ingest(self, args: list[str]) -> None:
        from modules import reference_corpus

        root = reference_corpus.reference_root()
        if not root or not root.is_dir():
            print_warn("reference corpus root is not configured or absent")
            return
        includes = self._all_flags(args, "--include")
        report = reference_corpus.ingest(root, include=includes or None)
        print_succ(
            f"ingested {report.written} events from {report.rows} rows across {report.files} files "
            f"({report.skipped} skipped)"
        )
        if report.reasons:
            print_msg("skips: " + ", ".join(f"{key}={value}" for key, value in sorted(report.reasons.items())))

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

    def _metrics(self, args: list[str]) -> None:
        from modules import reference_corpus, replay_harness

        task = extract_flag(args, "--task") or ""
        if not task:
            print_error("metrics requires --task <id>")
            return
        metrics = replay_harness.collect_metrics(task)
        out = extract_flag(args, "--out")
        if out:
            path = Path(out)
        elif "--local-cache" in args:
            path = _LOCAL_CACHE_DIR / "metrics" / f"{task}.json"
        else:
            root = reference_corpus.reference_root()
            path = (root / "derived" / "metrics" / f"{task}.json") if root else None
        if path is not None:
            replay_harness.write_metrics(metrics, path)
            print_succ(f"metrics written to {path}")
        else:
            print_msg(json.dumps(metrics.to_dict(), indent=2))
            return
        data = metrics.to_dict()
        print_msg(
            f"commands={data['commands']} ok={data['commands_ok']} failed={data['commands_failed']} "
            f"intents={data['intents_total']} exhausted={data['intents_exhausted']} "
            f"quality={data['decision_quality_mean']} detection={data['mean_detection_prob']}"
        )

    def _chains(self, args: list[str]) -> None:
        from modules import reference_corpus, transcript_import

        transcript = extract_flag(args, "--transcript") or ""
        verb_map = extract_flag(args, "--map") or ""
        if not transcript or not verb_map:
            print_error("chains requires --transcript FILE --map FILE")
            return
        root = reference_corpus.reference_root()
        if not root:
            print_warn("reference corpus root is not configured")
            return
        result = transcript_import.import_transcript(Path(transcript), Path(verb_map), root / "derived" / "chains")
        print_succ(
            f"steps={result['steps']} written={result['written']} chains={result['chains']} "
            f"skipped={result['skipped']}"
        )

    def _bench(self, args: list[str]) -> None:
        from modules import loop_ai_bridge, reference_corpus, replay_harness, rl_trainer
        from modules.lazy_engine import LazyEngine
        from modules.lazy_loop import ExplorationGraph
        from modules.lazy_runner import LoopRunConfig, run_loop
        from modules.loop import paths as loop_paths

        replay = extract_flag(args, "--replay") or ""
        if not replay:
            print_error("bench requires --replay FILE")
            return
        index = replay_harness.RecordedCommandIndex.from_jsonl(Path(replay))
        if not len(index):
            print_warn("no recorded commands in the replay file")
            return
        root = reference_corpus.reference_root()
        if root is None:
            print_warn("reference corpus root is not configured")
            return
        shell = self._resolve_shell()
        if shell is None:
            print_error("bench needs a registered shell")
            return
        rounds_raw = extract_flag(args, "--rounds") or "8"
        max_intents_raw = extract_flag(args, "--max-intents") or "12"
        try:
            rounds = max(1, int(rounds_raw))
            max_intents = max(1, int(max_intents_raw))
        except ValueError:
            print_error("--rounds and --max-intents expect integers")
            return
        goal = extract_flag(args, "--goal") or ""
        if not goal:
            goal_file = root / "labels" / "bench_goal.txt"
            goal = (
                goal_file.read_text(encoding="utf-8").strip()
                if goal_file.is_file()
                else "complete the recorded reference objective"
            )
        run_id = time.strftime("%Y%m%d%H%M%S")
        bench_dir = root / "derived" / "bench" / run_id
        bench_dir.mkdir(parents=True, exist_ok=True)
        executor = replay_harness.RecordedExecutor(index)
        target = ""
        for row in index.rows():
            match = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", row.command)
            if match:
                target = match.group(0)
                break
        config = LoopRunConfig(
            goal=goal,
            target=target,
            rounds=rounds,
            workers=1,
            profile="reference-bench",
            replay=True,
            replay_executor=executor,
            progress=False,
            rounds_set=True,
            workers_set=True,
            no_bootstrap=True,
            no_preflight=True,
        )
        env_keys = (
            "LAZYOWN_RL_QVALUES",
            "LAZYOWN_RL_EPSILON",
            "LAZYOWN_LOOP_WORKSPACE",
            "LAZYOWN_LOOP_DB",
            "LAZYOWN_HEBB_DB",
        )
        previous = {key: os.environ.get(key) for key in env_keys}
        for source, name in (
            (rl_trainer.qvalues_path(), "qvalues.json"),
            (rl_trainer.epsilon_path(), "epsilon.json"),
        ):
            try:
                if source.is_file():
                    (bench_dir / name).write_bytes(source.read_bytes())
            except OSError:
                pass
        os.environ["LAZYOWN_RL_QVALUES"] = str(bench_dir / "qvalues.json")
        os.environ["LAZYOWN_RL_EPSILON"] = str(bench_dir / "epsilon.json")
        os.environ["LAZYOWN_LOOP_WORKSPACE"] = str(bench_dir)
        os.environ["LAZYOWN_LOOP_DB"] = str(bench_dir / "loop_state.db")
        os.environ["LAZYOWN_HEBB_DB"] = str(bench_dir / "hebb.sqlite")
        rl_trainer.reset_trainer()
        loop_ai_bridge.reset_singletons("rl_trainer", "moe_router")
        metrics = replay_harness.ReplayMetrics()
        task_id = ""
        try:
            with (
                loop_paths.store_dir_override(bench_dir / "store"),
                replay_harness.audit_dir_override(bench_dir / "audit"),
                replay_harness.replay_mode(),
            ):
                try:
                    engine = LazyEngine()
                    created = engine.create_task(goal)
                    task_id = str(created.get("task_id", "") or "")
                except Exception as exc:
                    print_warn(f"bench task creation failed: {exc}")
                if task_id:
                    try:
                        graph = ExplorationGraph(task_id)
                        seen: set[str] = set()
                        for row in index.rows():
                            verb = row.command.split()[0].lower() if row.command.split() else ""
                            if not verb or verb in seen:
                                continue
                            graph.add_node(
                                "intent",
                                f"probe {row.command}"[:200],
                                priority=8,
                                meta={"tool_class": verb},
                            )
                            seen.add(verb)
                            if len(seen) >= max_intents:
                                break
                        config.task_id = task_id
                        print_msg(f"bench task {task_id}: {len(seen)} recorded intent(s) seeded")
                    except Exception as exc:
                        print_warn(f"intent seeding failed: {exc}")
                result = run_loop(shell, self.params, config)
                task_id = str((result or {}).get("task_id", task_id) or task_id)
                metrics = replay_harness.collect_metrics(
                    task_id,
                    executor.stats(),
                    audit_dir=bench_dir / "audit",
                    store_dir=bench_dir / "store",
                )
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            rl_trainer.reset_trainer()
            loop_ai_bridge.reset_singletons("rl_trainer", "moe_router")
        replay_harness.write_metrics(metrics, bench_dir / "metrics.json")
        executed: list[str] = []
        traffic_path = bench_dir / "store" / f"traffic_{task_id}.jsonl"
        try:
            for line in traffic_path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict) and row.get("command"):
                    executed.append(str(row["command"]))
        except OSError:
            executed = []
        policy = replay_harness.policy_similarity(executed, [row.command for row in index.rows()])
        (bench_dir / "policy.json").write_text(json.dumps(policy, indent=2), encoding="utf-8")
        print_msg(
            f"policy: overlap={policy['class_overlap']:.2f} lcs={policy['lcs_ratio']:.2f} "
            f"exact={policy['exact_ratio']:.2f} executed={policy['executed']} recorded={policy['recorded']}"
        )
        scrubbed = reference_corpus.scrub_tree(bench_dir)
        if scrubbed:
            print_msg(f"scrubbed embedded secrets from {scrubbed} bench artefact(s)")
        reference_file = root / "labels" / "reference_metrics.json"
        if reference_file.is_file():
            try:
                reference = json.loads(reference_file.read_text(encoding="utf-8"))
                comparison = replay_harness.compare(metrics.to_dict(), reference)
                (bench_dir / "compare.json").write_text(
                    json.dumps(comparison, indent=2), encoding="utf-8"
                )
                print_msg(
                    f"improved={comparison['improved']} regressed={comparison['regressed']}"
                )
            except (OSError, json.JSONDecodeError):
                pass
        print_succ(
            f"bench {run_id}: commands={metrics.commands} hits={metrics.replay_hits} "
            f"misses={metrics.replay_misses} quality={metrics.decision_quality_mean:.3f}"
        )
        print_msg(f"metrics: {bench_dir / 'metrics.json'}")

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

    def _azure_assets(self, _args: list[str]) -> None:
        from modules import reference_cloud, reference_corpus

        root = reference_corpus.reference_root()
        if not root:
            print_warn("reference corpus root is not configured")
            return
        inventory = reference_cloud.ingest_azure_state(root)
        if not inventory.get("written"):
            print_warn("no Azure state snapshots found under the corpus raw tree")
            return
        print_succ(
            f"{len(inventory['assets'])} asset(s), "
            f"{inventory['privileged_principals']} privileged principal(s) "
            f"-> {inventory['path']}"
        )
        for asset in inventory["assets"][:10]:
            print_msg(f"  {asset['name']}: {asset['role']} ({asset['score']:.2f})")
        network = inventory.get("network", {})
        print_msg(
            f"network: groups={network.get('security_groups', 0)} "
            f"rules={network.get('security_rules', 0)} allow_inbound={network.get('allow_inbound', 0)}"
        )

    def _label(self, args: list[str]) -> None:
        from modules import local_llm_batch, reference_corpus

        job = extract_flag(args, "--job") or ""
        limit_raw = extract_flag(args, "--limit") or str(local_llm_batch.DEFAULT_LIMIT)
        if not job:
            print_error("label requires --job NAME")
            return
        try:
            limit = int(limit_raw)
        except ValueError:
            print_error(f"label --limit must be an integer (got {limit_raw!r})")
            return
        root = reference_corpus.reference_root()
        if not root:
            print_warn("reference corpus root is not configured")
            return
        report = local_llm_batch.run_label_job(job, root, limit=limit)
        print_succ(f"job={job} processed={report['processed']} accepted={report['accepted']} fallback={report['fallback']}")

    def _pipeline(self, args: list[str]) -> None:
        from modules import local_llm_batch, reference_corpus

        jobs = extract_flag(args, "--jobs") or _DEFAULT_LABEL_JOBS
        root = reference_corpus.reference_root()
        if not root:
            print_warn("reference corpus root is not configured")
            return
        report = local_llm_batch.run_pipeline([job for job in jobs.split(",") if job], root)
        print_succ("pipeline: " + json.dumps(report))
