"""Reference-corpus import surfaces.

Remote fetch, ingestion, transcript chains, campaign distillation, Azure
asset snapshots, LLM labelling and the batched labelling pipeline. Mixed
into :class:`cli.commands.reference_corpus.ReferenceCorpusCommandSet`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from cli.commands._base import extract_flag
from utils import print_error, print_msg, print_succ, print_warn

_DEFAULT_LABEL_JOBS = "technique,lessons"


class ReferenceCorpusImportMixin:
    """Import handlers for the ``refcorpus`` dispatcher."""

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
            f"steps={result['steps']} written={result['written']} chains={result['chains']} skipped={result['skipped']}"
        )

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
        print_succ(
            f"job={job} processed={report['processed']} accepted={report['accepted']} fallback={report['fallback']}"
        )

    def _pipeline(self, args: list[str]) -> None:
        from modules import local_llm_batch, reference_corpus

        jobs = extract_flag(args, "--jobs") or _DEFAULT_LABEL_JOBS
        root = reference_corpus.reference_root()
        if not root:
            print_warn("reference corpus root is not configured")
            return
        report = local_llm_batch.run_pipeline([job for job in jobs.split(",") if job], root)
        print_succ("pipeline: " + json.dumps(report))
