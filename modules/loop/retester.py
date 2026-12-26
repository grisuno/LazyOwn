"""Retester contract extracted from ``modules.lazy_loop``.

``Retester`` re-executes a finding's evidence under the optional
authorization gate, decides a retest verdict and binds fresh evidence
back to the finding. The few helpers still owned by the host module
(scan/exploit classification, target resolution for a command, the
citation service binding) resolve through call-time lookups so their
historical seams keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import re
import shlex

from modules.loop.evidence import citation_enabled, extract_quote
from modules.loop.finding_class import class_for_finding, evidence_supports_class


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


RETEST_MAX_ATTEMPTS = 2
RETEST_VERDICTS = ("reproduced", "fixed", "inconclusive", "skipped")
_SHELL_UID_RE = re.compile(r"uid=\d+")
_BLOCKED_MARKS = (
    "401",
    "403 forbidden",
    "waf",
    "blocked",
    "unreachable",
    "connection refused",
    "no route",
    "timeout",
    "login required",
    "unauthorized",
    "captcha",
    "unable to negotiate",
    "couldn't get address",
    "no matching key exchange method",
    "no matching host key type",
    "no servers could be reached",
)
_SUCCESS_MARKS = ("200", "vulnerable", "cve", "exploit", "open tcp")
_CONTROL_MARKS = tuple(mark for mark in _SUCCESS_MARKS if mark != "200")


def _is_scan_command(*args, **kwargs):
    """Classify a command as a scan through the host implementation."""
    from modules import lazy_loop as _host

    return _host._is_scan_command(*args, **kwargs)


def _is_exploit_command(*args, **kwargs):
    """Classify a command as an exploit through the host implementation."""
    from modules import lazy_loop as _host

    return _host._is_exploit_command(*args, **kwargs)


def _is_codemode_reference(command: str) -> bool:
    """Return True for the synthetic ``lazymode:script#<id>`` label.

    Code-mode workers record one transcript command label per script;
    it is provenance, not an executable shell command. Replaying it
    literally always fails and proves nothing about the finding.

    Args:
        command: Candidate replay command.

    Returns:
        True when the command is the code-mode transcript label.
    """
    return str(command or "").strip().startswith("lazymode:script#")


def _exploit_target(*args, **kwargs):
    """Resolve the target of an exploit command through the host."""
    from modules import lazy_loop as _host

    return _host._exploit_target(*args, **kwargs)


def citation_service_bound(*args, **kwargs):
    """Return the bound citation service through the host implementation."""
    from modules import lazy_loop as _host

    return _host.citation_service_bound(*args, **kwargs)


class Retester:
    """Re-execute finding evidence under an optional authorization gate."""

    def __init__(
        self, graph: _host().ExplorationGraph, activity: _host().ActivityLog, traffic: _host().TrafficLog, gate=None
    ) -> None:
        """Bind retester to task collaborators.

        Args:
            graph: Exploration graph holding findings.
            activity: Activity log.
            traffic: Traffic log for replay records.
            gate: Optional callable ``(command) -> refusal``; a non-empty
                refusal blocks the replay (scope, guard, opsec).
        """
        self.graph = graph
        self.activity = activity
        self.traffic = traffic
        self.gate = gate

    def retest(self, finding_id: int, executor=None, note: str = "") -> dict:
        """Re-execute finding evidence to reproduced/fixed/inconclusive.

        Faithful to the reference retester: minimal targeted replay of the stored
        PoC, inconclusive when the environment blocks a decision (auth, WAF,
        unreachable, thin evidence) — one failed request never proves fixed.
        """
        finding = self.graph.get(int(finding_id))
        if finding is None or finding.kind != "finding":
            raise KeyError(f"unknown finding: {finding_id}")
        try:
            from modules.loop.findings_flow import retest_allowed

            if not retest_allowed(str(finding.meta.get("status", ""))):
                self.activity.emit(
                    "retester",
                    "skip",
                    f"finding #{finding_id}: status {finding.meta.get('status', '')} is not retestable",
                )
                return {"finding_id": finding_id, "verdict": "skipped", "attempts": 0}
        except Exception:
            pass
        attempts = 0
        verdict = "inconclusive"
        evidence = ""
        poc = str(finding.meta.get("poc", "") or finding.text or "")[:300]
        finding_class = class_for_finding(finding.meta, finding.text)
        command = (poc.splitlines() or [""])[0][:300] or f"curl -sS -m 20 -I {finding.text[:120]}"
        if _is_codemode_reference(command):
            verdict = "inconclusive"
            evidence = "[skipped] lazymode script reference is not a replayable command"
        elif _is_scan_command(command):
            verdict = "inconclusive"
            evidence = "[skipped] scan commands are not replayed during retest"
        elif (session := self._session_verdict(finding, command)) is not None:
            verdict, evidence, attempts = session
        elif citation_enabled() and (citation := self._citation_verdict(finding)) is not None:
            verdict, evidence, attempts = citation
        else:
            structured = self._structured_verdict(finding)
            if structured is not None:
                verdict, evidence, attempts = structured
            else:
                for _ in range(RETEST_MAX_ATTEMPTS):
                    attempts += 1
                    refusal = str(self.gate(command) or "") if self.gate is not None else ""
                    if refusal:
                        verdict = "inconclusive"
                        evidence = f"[blocked] retest replay refused: {refusal}"[:300]
                        break
                    try:
                        if executor is not None:
                            evidence = str(executor(command) or "")
                        else:
                            from modules.auto_registry import execute_streaming as _stream

                            evidence = str(_stream(command) or "")
                    except Exception as exc:
                        evidence = f"retest failed: {exc}"
                    self.traffic.record("bash", command, evidence, {"retest": finding_id})
                    lowered = evidence.lower()
                    if any(mark in lowered for mark in _BLOCKED_MARKS) or not evidence.strip():
                        verdict = "inconclusive"
                        evidence += f"\n[blocked: {note or 'environment or evidence too thin to decide'}]"[:300]
                        break
                    if any(mark in lowered for mark in _SUCCESS_MARKS):
                        if finding_class and not evidence_supports_class(finding_class, evidence):
                            verdict = "inconclusive"
                            evidence = (
                                f"[typed] replay output matched generic success keywords but carried no "
                                f"{finding_class} evidence; keyword alone never proves the declared class\n"
                                + evidence[:600]
                            )
                            break
                        verdict = "reproduced"
                        break
                    if any(mark in lowered for mark in ("patched", "no longer", "remediated", "not vulnerable")):
                        verdict = "fixed"
                        break
        if verdict == "reproduced" and any(mark in evidence.lower() for mark in _BLOCKED_MARKS):
            verdict = "inconclusive"
            evidence = "[blocked] replay evidence carries a connection failure; no positive proof\n" + evidence[:600]
            attempts = max(attempts, 1)
        negative_control = "missing"
        if verdict in ("reproduced", "fixed"):
            negative_control, control_evidence = self._negative_control(finding, command, evidence, executor)
            if negative_control in ("failed", "blocked"):
                verdict = "inconclusive"
                evidence = (control_evidence + "\n" + evidence)[:1000]
        if verdict in ("reproduced", "fixed") and not evidence.strip():
            verdict = "inconclusive"
            evidence = "[typed] verdict without evidence is never accepted"
        if verdict not in RETEST_VERDICTS:
            verdict = "inconclusive"
        finding.meta["retest"] = {
            "verdict": verdict,
            "attempts": attempts,
            "evidence": evidence[:1000],
            "negative_control": negative_control,
            "note": note[:300],
        }
        if verdict == "reproduced":
            finding.state = "done"
            finding.meta["vstate"] = "confirmed"
            finding.meta["level"] = "critical" if str(finding.meta.get("severity", "")) == "critical" else "confirmed"
            finding.meta["severity_verified"] = True
        elif verdict == "fixed":
            finding.state = "done"
            finding.meta["status"] = "fixed"
            finding.meta["vstate"] = "discarded"
        else:
            finding.state = "done"
            finding.meta["status"] = "inconclusive"
            finding.meta["vstate"] = "partial"
            finding.meta["retest_terminal"] = True
            finding.meta["severity_verified"] = False
            finding.meta["level"] = "identified"
        self.graph.persist()
        self.activity.emit("retester", "verdict", f"finding #{finding_id}: {verdict} ({attempts} attempts)")
        try:
            from modules.outcome_bus import record_event

            record_event(
                kind="finding",
                task_id=self.graph.task_id,
                title=f"retest #{finding_id}: {verdict}",
                severity=str(finding.meta.get("severity", "")),
                mitre_id=str(finding.meta.get("technique_id", "")),
                confidence=1.0,
                success=verdict == "reproduced",
                source="retester",
                command=command,
                output=str(evidence)[:1500],
                artifacts=list(finding.meta.get("traffic_refs", []) or []),
                metadata={
                    "finding_id": finding_id,
                    "finding_ref": str(finding_id),
                    "verdict": verdict,
                    "technique_id": str(finding.meta.get("technique_id", "")),
                    "state": str(finding.meta.get("vstate", "")),
                    "level": str(finding.meta.get("level", "")),
                    "refresh_report": False,
                },
            )
        except Exception:
            pass
        return {"finding_id": finding_id, "verdict": verdict, "attempts": attempts}

    def _negative_control(
        self, finding: _host().ExplorationNode, command: str, evidence: str, executor=None
    ) -> tuple[str, str]:
        """Replay the stored benign baseline of a positive verdict.

        A reproduced or fixed verdict only means the anomaly belongs to
        the vulnerability when an equivalent request without the exploit
        payload does not show it. No baseline is stored for most
        findings, and guessing one from the payload is never safe, so a
        missing control is recorded as such instead of invented.

        Args:
            finding: Finding under retest.
            command: Exploit replay command the control must differ from.
            evidence: Exploit replay evidence whose markers must stay specific.
            executor: Optional command executor.

        Returns:
            ``(state, evidence)`` with state ``passed``, ``failed``,
            ``blocked`` or ``missing``.
        """
        from modules.loop.negative_controls import choose_control

        control = choose_control(finding.meta)
        if not control:
            return "missing", ""
        if control == command:
            return "blocked", "[control] negative control equals the exploit request; nothing to compare"
        refusal = str(self.gate(control) or "") if self.gate is not None else ""
        if refusal:
            return "blocked", f"[control] negative control refused: {refusal}"[:300]
        try:
            if executor is not None:
                output = str(executor(control) or "")
            else:
                from modules.auto_registry import execute_streaming as _stream

                output = str(_stream(control) or "")
        except Exception as exc:
            return "blocked", f"[control] negative control failed to run: {exc}"[:300]
        self.traffic.record("bash", control, output, {"retest_control": finding.node_id})
        lowered = output.lower()
        if not output.strip() or any(mark in lowered for mark in _BLOCKED_MARKS):
            return "blocked", f"[control] negative control inconclusive:\n{output[:300]}"
        shared = [mark for mark in _CONTROL_MARKS if mark in evidence.lower() and mark in lowered]
        if shared:
            return "failed", (
                f"[control] the benign baseline shows the same anomaly markers ({', '.join(shared)}); "
                f"the signal is not specific to the vulnerability:\n{output[:400]}"
            )
        return "passed", ""

    def _session_verdict(self, finding: _host().ExplorationNode, command: str) -> tuple[str, str, int] | None:
        """Verify an exploitation-verb finding via a live session, never by replay.

        A finding whose PoC head is an access-establishing verb (``auto_pwn``
        and peers) must not be re-executed during retest: that re-exploits the
        target and opens a duplicate session (the double ``auto_pwn`` bug). When
        a live shell for the target is cached, one idempotent probe (``id -u``)
        confirms it under a ``(target, vector)`` effect lock; otherwise the
        verdict is inconclusive with an explicit note rather than a blind
        re-exploit. Fail-open: any error returns None so the ordinary replay
        path still runs.

        Args:
            finding: Finding node under retest.
            command: First PoC line the ordinary path would replay.

        Returns:
            ``(verdict, evidence, attempts)`` when the finding is
            exploit-class, or None when it should follow the replay path.
        """
        if not _is_exploit_command(command):
            return None
        try:
            vector = shlex.split(command)[0]
        except (ValueError, IndexError):
            vector = (command or "exploit").split(" ", 1)[0]
        target = _exploit_target(command, finding)
        probe = None
        if target:
            claimed = False
            try:
                from modules.atomic_exploit_bridge import (
                    claim_effect,
                    probe_live_shell,
                    release_effect,
                )

                claimed = claim_effect(target, vector)
                probe = probe_live_shell(target)
            except Exception:
                probe = None
            finally:
                if claimed:
                    try:
                        release_effect(target, vector)
                    except Exception:
                        pass
        if probe is not None:
            output = str(probe.get("output", ""))
            owner = str(probe.get("owner", ""))
            uid = _SHELL_UID_RE.search(output)
            marker = uid.group(0) if uid else "live shell"
            return (
                "reproduced",
                f"[session] {vector} on {target} verified via live shell {owner}: {marker} :: {output[:200]}",
                1,
            )
        stored = f"{finding.text or ''}\n{str(finding.meta.get('poc', '') or '')}"
        uid_capture = _SHELL_UID_RE.search(stored)
        failure_poisoned = any(
            mark in stored.lower()
            for mark in ("connection refused", "unable to negotiate", "couldn't get address", "no route")
        )
        if uid_capture and not failure_poisoned:
            return (
                "reproduced",
                f"[evidence] {vector} on {target}: captured run output proves {uid_capture.group(0)} "
                f"(live re-probe unavailable)",
                0,
            )
        return (
            "inconclusive",
            f"[blocked] {vector} not replayed during retest (re-exploitation suppressed); "
            f"no live session on {target or 'target'} to verify",
            0,
        )

    def _citation_verdict(self, finding: _host().ExplorationNode) -> tuple[str, str, int] | None:
        """Verify a finding by verbatim citation of already-captured output.

        LazyOwn evidence rule: a quote bound to captured output proves the
        finding without re-executing anything — but only when the cited
        record carries evidence of the finding's declared class. A quote
        that merely binds to output that does not satisfy the class
        predicate (a T1005 collection dump quoted as SQLi, say) yields an
        explicit inconclusive instead of ``reproduced``.

        Args:
            finding: Finding node to verify.

        Returns:
            ``(verdict, evidence, attempts)`` or None.
        """
        try:
            quote = str(finding.meta.get("quote", "") or "") or extract_quote(
                f"{finding.text} {finding.meta.get('poc', '')}"
            )
            if not quote:
                return None
            service = citation_service_bound()
            verification = service.verify(quote, self.traffic)
            if not verification.get("verified"):
                return None
            evidence = (
                f"[citation] verbatim proof found in captured output "
                f"(command: {verification.get('command', '')[:160]}, age {verification.get('age')}s)"
            )
            finding_class = class_for_finding(finding.meta, finding.text)
            cited_output = str(verification.get("output", "") or "")
            if finding_class and not evidence_supports_class(finding_class, cited_output):
                self.activity.emit(
                    "retester",
                    "citation",
                    f"finding #{finding.node_id}: citation binds but output carries no "
                    f"{finding_class} evidence; inconclusive",
                )
                return (
                    "inconclusive",
                    "[citation] quote binds to captured output but the output carries no "
                    f"{finding_class} evidence; typed predicate not satisfied",
                    0,
                )
            self.activity.emit("retester", "citation", f"finding #{finding.node_id} verified via captured citation")
            return ("reproduced", evidence, 0)
        except Exception:
            return None

    def _structured_verdict(self, finding: _host().ExplorationNode) -> tuple[str, str, int] | None:
        """Try read-only structured checks before any heuristic grep.

        Args:
            finding: Finding node with text/poc evidence.

        Returns:
            ``(verdict, evidence, attempts)`` when checks ran, None when
            no check could be planned.
        """
        try:
            from modules import lazy_verify

            poc = str(finding.meta.get("poc", "") or finding.text or "")
            used_kinds = [str(kind) for kind in (finding.meta.get("verified_kinds") or []) if str(kind)]
            result = None
            try:
                from modules.loop import falsifier

                if used_kinds and falsifier.enabled():
                    alternative = falsifier.retest_distinct(finding.text, poc, used_kinds=used_kinds)
                    if alternative.get("distinct") and alternative.get("check"):
                        result = {"verdict": alternative.get("verdict", "inconclusive"), "checks": [alternative["check"]]}
            except Exception:
                result = None
            if result is None:
                result = lazy_verify.verify_finding(finding.text, poc)
        except Exception:
            return None
        checks = result.get("checks") or []
        if not checks:
            return None
        try:
            seen_kinds = {str(kind) for kind in (finding.meta.get("verified_kinds") or [])}
            seen_kinds.update(str(row.get("kind", "")) for row in checks if row.get("kind"))
            finding.meta["verified_kinds"] = sorted(seen_kinds)
        except Exception:
            pass
        verdict = result.get("verdict", "inconclusive")
        interpretation = {}
        try:
            from modules import lazy_checks, lazy_cve_feed

            cve = lazy_checks.extract_cve(str(finding.meta.get("cve", "") or finding.text or ""))
            ranges = lazy_cve_feed.range_for_cve(cve, allow_network=False) if cve else {}
            interpretation = lazy_checks.interpret_checks(
                checks,
                cve=cve,
                stored_version=str(finding.meta.get("version", "") or ""),
                ranges=ranges or {},
            )
            if interpretation.get("verdict") == lazy_checks.VERSION_CHANGED and verdict == "reproduced":
                verdict = "inconclusive"
            elif interpretation.get("verdict") == lazy_checks.REAFFIRMED and verdict == "inconclusive":
                verdict = "reproduced"
        except Exception:
            interpretation = {}
        lines = [
            f"[{row.get('verdict')}] {row.get('kind')}: {row.get('command', '')[:120]}"
            f" :: {str(row.get('evidence', ''))[:160]}"
            for row in checks
        ]
        if interpretation:
            lines.append(
                f"[{interpretation.get('verdict')}] version recheck: "
                f"observed={interpretation.get('observed_version') or '-'} stored={interpretation.get('stored_version') or '-'}"
            )
        if interpretation:
            finding.meta["version_recheck"] = interpretation
        return verdict, "\n".join(lines), len(checks)

    def retest_context(self, finding_id: int) -> dict:
        """Return finding + PoC + assets + constraints like get_finding_retest_context."""
        finding = self.graph.get(int(finding_id))
        if finding is None or finding.kind != "finding":
            raise KeyError(f"unknown finding: {finding_id}")
        return {
            "finding_id": finding_id,
            "text": finding.text,
            "meta": dict(finding.meta),
            "anchors": self.graph.anchors_for(finding.node_id),
            "evidence": _host().EvidenceStore(self.graph.task_id).for_finding(int(finding_id)),
        }
