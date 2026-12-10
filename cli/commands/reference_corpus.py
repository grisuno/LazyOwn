"""Reference-corpus operator commands.

Every subcommand is local-only: it reads or writes the corpus root resolved
from the existing heavy-asset storage configuration and never touches a
target. Durable artefacts stay on the external root; only rebuildable
caches may be written under ``sessions/reference-corpus``.

The handler families live in sibling mixins to keep each file scoped:
``reference_corpus_import`` (fetch/ingest/distill/label),
``reference_corpus_query`` (priors/calibrate/lessons/graph/purple) and
``reference_corpus_bench`` (metrics/replay/bench). This module owns the
single ``refcorpus`` dispatcher plus status and selfcheck.
"""

from __future__ import annotations

import shlex

import cmd2

from cli.commands._base import LazyOwnCommandSet
from cli.commands.reference_corpus_bench import ReferenceCorpusBenchMixin
from cli.commands.reference_corpus_import import ReferenceCorpusImportMixin
from cli.commands.reference_corpus_query import ReferenceCorpusQueryMixin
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


class ReferenceCorpusCommandSet(
    ReferenceCorpusImportMixin,
    ReferenceCorpusQueryMixin,
    ReferenceCorpusBenchMixin,
    LazyOwnCommandSet,
):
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
