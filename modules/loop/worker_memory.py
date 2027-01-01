from __future__ import annotations

import logging
import re

from modules.loop_guardrails import FactVectorStore

log = logging.getLogger(__name__)

_AMBIENT_NOISE_RE = re.compile(r"loop:agent-error|Error code: \d{3}|Rate limit reached", re.IGNORECASE)
_SHELL_EVIDENCE_RE = re.compile(r"uid=\d+\(|\[SHELL\]|SHELL OBTAINED|interactive shell obtained", re.IGNORECASE)


class WorkerMemoryMixin:
    """Durable and in-session memory behaviour for a loop worker.

    Groups the worker's failure counters, task-scoped vector memory and
    reactive absorption so the executing worker stays a thin coordinator.
    Every method binds to the host ``Worker`` through ``self`` and relies
    on the collaborators the worker sets in ``__init__`` (``activity``,
    ``store``, ``task_id``) plus ``_target_for`` for target resolution.
    """

    _ABSORB_OUTPUT_LIMIT = 4000

    def _failure_memory(self):
        """Return the durable failure memory, or None when unusable.

        The memory keeps per-target failure counters across loop
        restarts so an exhausted command never burns another round. A
        missing store directory is created by the memory itself and any
        import failure degrades to no memory at all.

        Returns:
            ``modules.auto_loop_memory.FailureMemory`` instance bound to
            the lazy store, or None.
        """
        try:
            from modules.auto_loop_memory import FailureMemory
            from modules.lazy_loop import _store_path

            return FailureMemory(_store_path("failure_memory.json"))
        except Exception:
            return None

    def _fact_memory_store(self) -> FactVectorStore:
        """Task-scoped vector memory, created on first use."""
        if self._fact_store is None:
            from modules.lazy_loop import _store_path

            self._fact_store = FactVectorStore(_store_path(f"vector_facts_{self.task_id}.json"))
        return self._fact_store

    def _campaign_memory(self):
        """Campaign-scoped memory shared across tasks, created on first use."""
        if self._campaign_fact_store is None:
            from modules.campaign_store import CampaignStore
            from modules.session_cortex import CampaignMemory

            self._campaign_fact_store = CampaignMemory(CampaignStore())
        return self._campaign_fact_store

    def _task_executed_commands(self) -> set[str]:
        """Commands already executed anywhere in this task.

        The LLM planner sometimes re-proposes a verb (``lazynmap``,
        ``auto_pwn``) under a new intent. Replaying a finished command
        adds no information, so pooled steps are filtered against the
        task's whole tool history, not only the current intent.
        """
        out: set[str] = set()
        try:
            records = self.activity.read(10000)
        except Exception:
            return out
        for record in records:
            if str(record.get("kind", "")) != "tool":
                continue
            text = str(record.get("text", ""))
            command = text.split("] ", 1)[1] if "] " in text else text
            command = command.strip()
            if command:
                out.add(command[:200])
        return out

    def _attempted_families(self, exclude_intent: int = 0) -> set[str]:
        """Return action families already attempted anywhere in this task.

        Exact-command dedupe misses a re-worded repeat: ``bloodhound`` then
        ``collect BloodHound ZIP via alternate tooling`` or
        ``bloodhound-python`` reach the same tool with a different string.
        Collapsing both to an action family stops the planner/worker from
        burning a round on an action that already ran.

        Args:
            exclude_intent: Intent currently executing; its own history is
                not an attempt for this check.

        Returns:
            Lower-case family slugs (empty string removed).
        """
        from modules import lazy_loop

        families: set[str] = set()
        try:
            for node in self.graph.list("intent"):
                if int(node.node_id) == int(exclude_intent or 0):
                    continue
                if node.state in ("done", "blocked", "exhausted", "timeout", "failed"):
                    family = lazy_loop.action_family(node.text)
                    if family:
                        families.add(family)
        except Exception:
            pass
        for command in self._task_executed_commands():
            family = lazy_loop.action_family(command)
            if family:
                families.add(family)
        families.discard("")
        return families

    def _remember_fact(self, intent, command: str, output: str) -> None:
        """Embed one successful step into the task's vector memory."""
        try:
            target = self._target_for(intent)
            digest = f"{command} :: target {target} :: {output[:600]}"
            self._fact_memory_store().add(digest, meta={"intent": intent.node_id, "target": target})
        except Exception:
            pass

    def _recall_facts(self, query: str, k: int = 4) -> str:
        """Retrieve task and campaign facts relevant to the current step.

        Task memory is the freshest evidence; campaign memory adds what
        every earlier task learned. Results are deduplicated line-wise so
        one shared fact never appears twice in the prompt.

        Args:
            query: Current goal or step context.
            k: Maximum facts per memory.

        Returns:
            Prompt-ready lines, possibly empty.
        """
        blocks: list[str] = []
        try:
            blocks.append(self._fact_memory_store().search_block(query, k=k))
        except Exception as exc:
            log.debug("task fact recall unavailable: %s", type(exc).__name__)
        try:
            from modules.orchestrator_config import campaign_config

            cap = int(campaign_config().get("recall_facts", k) or k)
            blocks.append(self._campaign_memory().recall(query, k=max(1, min(k, cap))))
        except Exception as exc:
            log.debug("campaign fact recall unavailable: %s", type(exc).__name__)
        seen: set[str] = set()
        lines: list[str] = []
        for block in blocks:
            for line in str(block or "").splitlines():
                if line and line not in seen:
                    seen.add(line)
                    lines.append(line)
        combined = "\n".join(lines)
        if not combined:
            return ""
        try:
            from modules.loop.boundary import enabled as boundary_enabled, fence

            if boundary_enabled():
                return fence("memory", combined)
            return combined
        except Exception as exc:
            log.debug("memory fence unavailable, applying fence: %s", type(exc).__name__)
            try:
                from modules.loop.boundary import fence

                return fence("memory", combined)
            except Exception:
                return combined

    def _absorb_reaction(self, intent, command: str, output: str) -> None:
        """Park reactive decisions and reuse captured credentials in-session."""
        if output:
            self._attribute_outcome(intent, command, output)
        if not output or len(output) < 20:
            return
        self._remember_fact(intent, command, output)
        target = self._target_for(intent)
        try:
            from modules.mediation.contracts import MediationDomains
            from modules.mediation.hub import get_hub
            from modules.reaction_bridge import find_credentials

            creds = find_credentials(output[: self._ABSORB_OUTPUT_LIMIT])
            if creds:
                engines = get_hub().mediator_for(MediationDomains.ENGINES)
                queued = engines.retry_with_credentials(target, credentials=creds) if engines else 0
                self.activity.emit(
                    self.name,
                    "cred-reuse",
                    f"{queued} credential pair(s) from step output fed to retry engine ({target})",
                    intent_id=intent.node_id,
                )
        except Exception:
            pass
        try:
            from modules.mediation.contracts import MediationDomains
            from modules.mediation.hub import get_hub
            from modules.reaction_bridge import ReactionPick
            from modules.reaction_bridge import save_decisions as _save_reactions

            platform = "unknown"
            try:
                from modules.world_model import WorldModel

                platform = str(WorldModel().snapshot().get("hosts", {}).get(target, {}).get("platform", "unknown"))
            except Exception:
                platform = "unknown"
            engines = get_hub().mediator_for(MediationDomains.ENGINES)
            decisions = (
                engines.analyse(output[: self._ABSORB_OUTPUT_LIMIT], command, platform) if engines is not None else []
            )
            picks = [
                ReactionPick(
                    command=str(d.command), reason=str(d.reason), priority=int(d.priority), mitre=str(d.mitre_tactic)
                )
                for d in decisions
                if str(getattr(d, "command", "") or "").strip()
            ]
            if picks:
                _save_reactions(self.task_id, picks[:3])
                self.activity.emit(
                    self.name,
                    "reactive",
                    f"parked {len(picks[:3])} reactive decision(s) for next planner round",
                    intent_id=intent.node_id,
                )
        except Exception:
            pass

    def _attribute_outcome(self, intent, command: str, output: str) -> None:
        """Classify a step as ok/blocked/error and tally it per verb.

        A target that answers with a WAF or rate limiter is a strategy signal,
        not a dead end: recording the block lets the planner demote the verb on
        the next round and pivot instead of re-issuing it. Any failure here is
        swallowed so attribution never disturbs the execution path.

        Args:
            intent: Owning intent (for the activity trace).
            command: Executed command line.
            output: Captured output.
        """
        try:
            from modules.outcome_attribution import BLOCKED, AttributionLedger, classify

            scrubbed = "\n".join(line for line in str(output or "").splitlines() if not _AMBIENT_NOISE_RE.search(line))
            if _SHELL_EVIDENCE_RE.search(scrubbed):
                classification = "ok"
            else:
                classification = classify(scrubbed)
            verb = AttributionLedger(self.task_id).record(command, classification)
            if classification == BLOCKED and verb:
                self.activity.emit(
                    self.name,
                    "attribution",
                    f"target blocked verb '{verb}'; planner will demote it next round",
                    intent_id=intent.node_id,
                )
        except Exception:
            return
