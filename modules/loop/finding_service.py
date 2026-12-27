"""Finding service contract extracted from ``modules.lazy_loop``.

``FindingService`` reports findings into the exploration graph, ranks them
by severity, dedupes by signature and drives the background reporter.
Severity vocabulary, the reporter locks and the LLM pool stay owned by the
host and resolve through ``_host()`` at call time, keeping live config and
test seams intact.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

from modules.loop import finding_fingerprint, finding_verification
from modules.loop.evidence import extract_quote
from modules.loop.finding_class import class_for_finding
from modules.loop.vocabulary import SEV_RANK


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class FindingService:
    """Finding lifecycle: report/status/bind like finding_workflow."""

    def __init__(
        self, task_id: str, graph: _host().ExplorationGraph, activity: _host().ActivityLog, store=None
    ) -> None:
        """Bind service to task collaborators."""
        self.task_id = task_id
        self.graph = graph
        self.activity = activity
        self.store = store

    @staticmethod
    def _technique_for(vulnclass: str, text: str) -> str:
        """Resolve the ATT&CK technique id for a finding (no invented ids).

        Args:
            vulnclass: Declared vulnerability class slug.
            text: Finding text, scanned for known class marks as fallback.

        Returns:
            ``T####`` id or the class fallback when nothing maps.
        """
        try:
            from modules.killchain import VULNCLASS_FALLBACK_TECHNIQUE
            from modules.killchain import technique_for_vulnclass as _by_class

            known = _by_class(vulnclass)
            if known:
                return known
            lowered = str(text or "").lower()
            for mark, technique in _host()._VULNCLASS_MARKS:
                if re.search(rf"\b{re.escape(mark)}\b", lowered):
                    return technique
            return VULNCLASS_FALLBACK_TECHNIQUE
        except Exception:
            return ""

    def report(
        self,
        name: str,
        summary: str = "",
        poc: str = "",
        severity: str = "",
        vulnclass: str = "",
        intent_id: int = 0,
        asset_ids: list[int] | None = None,
        traffic_refs: list[str] | None = None,
        poe_level: int = 0,
        evidence_quotes: list[str] | None = None,
        auto_verify: bool = False,
    ) -> _host().ExplorationNode:
        """Register a finding with severity/evidence/dedupe like report_finding."""
        if auto_verify:
            poe_level, evidence_quotes = finding_verification.derive_fields(
                poe_level, evidence_quotes, [summary, poc]
            )
        text = f"{name.strip()} :: {(summary or poc)[:400]}".strip(" :")
        if not text:
            raise ValueError("finding name is required")
        existing = self.graph.has_finding(text)
        if existing is not None:
            self.activity.emit(
                "reporter",
                "dedupe",
                f"finding #{existing.node_id} already covers: {text[:120]}",
                intent_id=int(intent_id),
            )
            return existing
        try:
            from modules.loop import triage_model

            triage = triage_model.classify_text(
                text,
                self.graph.list("finding"),
                severity=str(severity or ""),
                vulnclass=str(vulnclass or ""),
            )
            if triage.get("reason"):
                self.activity.emit(
                    "reporter",
                    "triage",
                    f"advisory duplicate_id={triage.get('node_id', 0)} confidence={float(triage.get('confidence', 0.0)):.2f}: "
                    f"{triage.get('reason', '')[:160]}",
                    intent_id=int(intent_id),
                )
            if triage.get("duplicate"):
                duplicate = self.graph.get(int(triage.get("node_id", 0) or 0))
                if duplicate is not None:
                    return duplicate
        except Exception:
            pass
        sev = (severity or "").lower() if severity in _host().SEVERITIES else _host().finding_severity(text, poc)
        technique = self._technique_for(vulnclass, text)
        declared_class = class_for_finding({"vulnclass": vulnclass, "technique_id": technique}, text)
        try:
            from modules import lazy_findings

            initial_state, initial_level = lazy_findings.severity_tier(sev)
        except Exception:
            initial_state, initial_level = "hypothesis", "identified"
        fingerprint = finding_fingerprint.finding_fingerprint(
            vulnclass or declared_class,
            text,
            asset_ids=list(asset_ids or []),
            name=name,
            summary=summary,
            evidence=poc,
        )
        verification = finding_verification.assess(
            poe_level,
            evidence_quotes or [],
            [summary, poc],
        )
        meta = {
            "name": name[:200],
            "summary": summary[:1000],
            "poc": poc[:2000],
            "severity": sev,
            "vulnclass": (vulnclass or "")[:80],
            "technique_id": technique,
            "outcome_class": declared_class,
            "vstate": initial_state,
            "level": initial_level,
            "status": "pending",
            "sig": self.graph.finding_signature(text),
            "evidence_version": 1,
            "report": "",
            "quote": extract_quote(f"{summary} {poc}"),
            "traffic_refs": list(traffic_refs or []),
            "fingerprint": fingerprint,
        }
        finding_verification.attach(meta, verification)
        try:
            from modules.loop import falsifier

            if falsifier.enabled():
                context = {
                    "text": text,
                    "summary": summary,
                    "poc": poc,
                    "evidence": poc,
                    "behavior_verdict": meta.get("behavior_verdict", ""),
                    "duration_sec": meta.get("duration_sec"),
                    "honeytoken_hit": meta.get("honeytoken_hit", False),
                    "canary_hit": meta.get("canary_hit", False),
                }
                deception = falsifier.assess_finding(
                    f"{self.task_id}:{fingerprint}",
                    context,
                    task_id=self.task_id,
                )
                meta["deception"] = deception
                meta["deception_score"] = deception.get("score", 0.0)
                if deception.get("quarantined"):
                    meta["quarantined"] = True
                    if deception.get("definitive") or deception.get("enforce"):
                        meta["status"] = "quarantined"
        except Exception:
            pass
        node = self.graph.add_node("finding", text[:600], state="pending", meta=meta)
        if intent_id:
            self.graph.add_edge(int(intent_id), node.node_id, "proves")
        for asset_id in asset_ids or []:
            self.graph.anchor(node.node_id, int(asset_id))
        try:
            from modules.loop.findings_flow import evidence_version, finding_identity

            identity = finding_identity(node.node_id)
            node.meta["finding_ref"] = identity["finding_id"]
            node.meta["finding_node_id"] = node.node_id
            node.meta["evidence_hash"] = evidence_version(f"{summary} {poc}")
            self.graph.persist()
        except Exception:
            pass
        self.activity.emit(
            "reporter", "finding", f"finding #{node.node_id} [{sev}] {name[:120]}", intent_id=int(intent_id)
        )
        try:
            from modules.outcome_bus import record_event

            target = _host().resolve_target(self.task_id, self.store, self.graph) if self.store is not None else ""
            cve_match = re.search(r"CVE-\d{4}-\d{4,7}", text, re.IGNORECASE)
            record_event(
                kind="finding",
                target=target,
                host=target,
                task_id=self.task_id,
                intent_id=int(intent_id or 0),
                title=name[:200],
                description=(summary or poc)[:2000],
                severity=sev,
                cve=cve_match.group(0).upper() if cve_match else "",
                confidence=1.0,
                success=True,
                source="lazy_loop",
                command=poc[:500],
                output=((summary or poc)[:1500]),
                artifacts=list(traffic_refs or []),
                metadata={
                    "finding_id": node.node_id,
                    "finding_ref": str(node.node_id),
                    "vulnclass": vulnclass,
                    "technique_id": technique,
                    "state": node.meta.get("vstate", ""),
                    "level": node.meta.get("level", ""),
                    "refresh_report": False,
                },
            )
        except Exception:
            pass
        try:
            from modules.orchestrator_config import stage_enabled as _stage_enabled

            notify_enabled = _stage_enabled("notify")
        except Exception:
            notify_enabled = True
        if notify_enabled:
            _host().Notifier(self.store).emit(
                self.task_id,
                "finding_created",
                {"finding_id": node.node_id, "name": name[:200], "severity": sev},
            )
        self._draft_report(node)
        return node

    def _drafts_ready_path(self) -> Path:
        """Resolve the background draft result cache path."""
        return _host()._store_path(f"drafts_ready_{self.task_id}.json")

    def _draft_report(self, node: _host().ExplorationNode) -> None:
        """Reporter turn: draft the finding report (agent parity).

        With ``REPORTER_BACKGROUND_ENABLED`` the LLM call runs in a
        background thread and the result is committed on the next round
        by :meth:`apply_drafts` (same liveness pattern as compaction).
        Otherwise the draft is computed synchronously. Without a pool
        both paths are no-ops and the human workflow is unchanged.
        """
        try:
            pool = _host().LlmPool()
            chain = _host().task_llm_chain(self.store, self.task_id, role="verifier")
            if not pool.members() and not chain:
                return
            entry = {
                "name": node.meta.get("name", ""),
                "severity": node.meta.get("severity", ""),
                "summary": node.meta.get("summary", ""),
                "poc": node.meta.get("poc", ""),
                "traffic_refs": list(node.meta.get("traffic_refs", []) or []),
            }
            evidence_version = int(node.meta.get("evidence_version", 1))
            if not _host().REPORTER_BACKGROUND_ENABLED:
                self._write_draft(node.node_id, self._reporter_reply(pool, chain, entry), evidence_version)
                return
            inflight_key = f"{self.task_id}:{node.node_id}"
            with _host()._REPORTER_LOCK:
                if inflight_key in _host()._REPORTER_INFLIGHT:
                    return
                _host()._REPORTER_INFLIGHT.add(inflight_key)
            self.activity.emit(
                "reporter", "draft", f"finding #{node.node_id} report requested (background)", intent_id=0
            )

            def _work() -> None:
                try:
                    report = self._reporter_reply(pool, chain, entry)
                    if report:
                        payload = _host()._load_json(self._drafts_ready_path(), {"items": {}})
                        payload.setdefault("items", {})[str(node.node_id)] = {
                            "report": report,
                            "evidence_version": evidence_version,
                            "ts": _host()._now(),
                        }
                        _host()._save_json(self._drafts_ready_path(), payload)
                except Exception:
                    return
                finally:
                    with _host()._REPORTER_LOCK:
                        _host()._REPORTER_INFLIGHT.discard(inflight_key)

            threading.Thread(target=_work, daemon=True, name=f"reporter-{node.node_id}").start()
        except Exception:
            return

    def _reporter_reply(self, pool: _host().LlmPool, chain: list[dict], entry: dict) -> str:
        """Run the bounded reporter completion and return the markdown."""
        refs = entry.get("traffic_refs", []) or []
        try:
            from modules.loop import loop_prompts

            prompt = loop_prompts.effective(
                "finding_reporter",
                {
                    "Name": entry.get("name", ""),
                    "Severity": entry.get("severity", ""),
                    "Summary": str(entry.get("summary", ""))[:800],
                    "Poc": str(entry.get("poc", ""))[:1200],
                    "TrafficRefs": ", ".join(str(ref) for ref in refs[:8]),
                },
            )
        except Exception:
            prompt = (
                "You are the finding reporter of an authorized pentest. "
                "Write a concise markdown report for this finding with sections: "
                "Summary, Evidence, Impact, Remediation. Use ONLY the data given; "
                "do not invent CVEs or traffic.\n"
                f"Name: {entry.get('name', '')}\n"
                f"Severity: {entry.get('severity', '')}\n"
                f"Summary: {str(entry.get('summary', ''))[:800]}\n"
                f"PoC/Evidence: {str(entry.get('poc', ''))[:1200]}\n"
                f"Traffic refs: {', '.join(str(ref) for ref in refs[:8])}"
            )
        return str(pool.complete(prompt, max_tokens=500, members=chain or None, task_id=self.task_id) or "").strip()

    def _write_draft(self, finding_id: int, report: str, evidence_version: int) -> None:
        """Commit one reporter draft onto its finding node."""
        if not report:
            return
        node = self.graph.get(int(finding_id))
        if node is None or node.kind != "finding":
            return
        node.meta["report"] = report[:4000]
        node.meta["report_evidence_version"] = int(evidence_version)
        node.meta["report_generated_at"] = _host()._now()
        node.updated = _host()._now()
        self.graph._persist()
        self.activity.emit(
            "reporter",
            "report",
            f"finding #{finding_id} report drafted ({len(node.meta['report'])} chars)",
            intent_id=0,
        )

    def apply_drafts(self) -> int:
        """Commit finished background reporter drafts onto their findings.

        Called once per planner round; only drafts whose evidence
        version still matches the finding are applied, so an updated
        finding never inherits a stale report.
        """
        path = self._drafts_ready_path()
        payload = _host()._load_json(path, {"items": {}})
        items = dict(payload.get("items", {}) or {})
        if not items:
            return 0
        applied = 0
        for key, item in items.items():
            try:
                finding_id = int(key)
                report = str(item.get("report", "") or "").strip()
                version = int(item.get("evidence_version", 0) or 0)
            except (TypeError, ValueError):
                continue
            node = self.graph.get(finding_id)
            current = int((node.meta.get("evidence_version", 1) if node else -1) or 0)
            if node is None or node.kind != "finding" or not report or version != current:
                continue
            if node.meta.get("report"):
                continue
            node.meta["report"] = report[:4000]
            node.meta["report_evidence_version"] = version
            node.updated = _host()._now()
            applied += 1
        if applied:
            self.graph._persist()
            self.activity.emit("reporter", "apply", f"{applied} background report(s) committed", intent_id=0)
        payload["items"] = {}
        _host()._save_json(path, payload)
        return applied

    def set_status(self, finding_id: int, status: str) -> bool:
        """Transition finding status like the workflow disposition."""
        if status not in _host().FINDING_STATUSES:
            raise ValueError(f"status must be one of {_host().FINDING_STATUSES}")
        node = self.graph.get(int(finding_id))
        if node is None or node.kind != "finding":
            return False
        node.meta["status"] = status
        node.state = "done" if status in ("confirmed", "resolved", "fixed") else node.state
        node.updated = _host()._now()
        self.graph._persist()
        self.activity.emit("reporter", "status", f"finding #{finding_id} -> {status}")
        _host().Notifier(self.store).emit(
            self.task_id, "finding_status_changed", {"finding_id": int(finding_id), "status": status}
        )
        return True

    def update_report(self, finding_id: int, report: str) -> int:
        """Write the narrative report and bump the evidence version.

        Args:
            finding_id: Finding node id.
            report: Markdown report body.

        Returns:
            New evidence version, or 0 when the finding is unknown/empty.
        """
        text = (report or "").strip()
        node = self.graph.get(int(finding_id))
        if node is None or node.kind != "finding" or not text:
            return 0
        node.meta["report"] = text[:20000]
        version = int(node.meta.get("evidence_version", 1)) + 1
        node.meta["evidence_version"] = version
        node.meta["report_evidence_version"] = version
        node.meta["report_generated_at"] = _host()._now()
        node.updated = _host()._now()
        self.graph._persist()
        self.activity.emit("reporter", "report", f"finding #{finding_id} report v{version}")
        return version

    def stale_reports(self) -> list[dict]:
        """Return findings whose report trails the current evidence version."""
        from modules.loop import report_bundles

        return report_bundles.report_freshness_rows(self.graph)

    def ranked(self) -> list[_host().ExplorationNode]:
        """Findings ordered critical-first like the Markdown renderer."""
        return sorted(
            self.graph.list("finding"),
            key=lambda n: (SEV_RANK.get(str(n.meta.get("severity", "")), 5), n.node_id),
        )
