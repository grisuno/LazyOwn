"""Recorded-output benchmark surfaces for the reference corpus.

Metrics collection, replay indexes and the offline bench that runs the loop
against recorded command outputs. Mixed into
:class:`cli.commands.reference_corpus.ReferenceCorpusCommandSet`.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from cli.commands._base import extract_flag
from utils import print_error, print_msg, print_succ, print_warn

_LOCAL_CACHE_DIR = Path(__file__).resolve().parents[2] / "sessions" / "reference-corpus"


class ReferenceCorpusBenchMixin:
    """Benchmark handlers for the ``refcorpus`` dispatcher."""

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
            ):
                try:
                    engine = LazyEngine()
                    created = engine.create_task(goal)
                    task_id = str(created.get("task_id", "") or "")
                except Exception as exc:
                    print_error(f"bench task creation failed: {exc}")
                    return
                if not task_id:
                    print_error("bench task creation returned no task id")
                    return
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
                with replay_harness.replay_mode(task_id):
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
