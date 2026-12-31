"""Worker core extracted from ``modules.lazy_loop``.

``Worker`` executes exactly one claimed intent with real tools: it gates
the command (scope, OS, sudo, opsec), runs it through the executor,
records traffic and evidence, and settles the intent. The behaviour
mixins live in ``modules.loop.worker_*``; the host-owned helpers and
constants resolve through ``_host()`` at call time so live config and
test seams keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import re
import time
from typing import Any

from modules.loop.observation_blindspots import derive_scope
from modules.loop.worker_agentic import WorkerAgenticMixin
from modules.loop.worker_execution import WorkerExecutionMixin
from modules.loop.worker_gating import WorkerGatingMixin
from modules.loop.worker_lazymode import WorkerLazymodeMixin
from modules.loop.worker_memory import WorkerMemoryMixin
from modules.loop_guardrails import (
    EdrPacer,
    FactVectorStore,
    ListingNoiseDetector,
    RepeatDetector,
    listing_forbidden,
)


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class Worker(WorkerLazymodeMixin, WorkerAgenticMixin, WorkerExecutionMixin, WorkerGatingMixin, WorkerMemoryMixin):
    """Executes exactly ONE claimed intent with real tools."""

    def __init__(
        self,
        name: str,
        task_id: str,
        assets: _host().AssetGraph,
        graph: _host().ExplorationGraph,
        activity: _host().ActivityLog,
        traffic: _host().TrafficLog,
        guard: _host().Guard,
        store: _host().TaskStore,
        shell=None,
        ephemeral: bool = True,
    ) -> None:
        """Bind worker to task collaborators.
        Args:
            name: Worker identity used in every activity line.
            task_id: Task the worker serves.
            assets: Asset graph shared with the engine.
            graph: Exploration graph shared with the engine.
            activity: Activity log for the task.
            traffic: Traffic log for the task.
            guard: Command guard for the task.
            store: Task store for pause/kill/budget signals.
            shell: Optional live shell handle for steering.
            ephemeral: When True the worker closes its shell and
                unregisters itself in ``_finish`` (one-shot use). Pool
                workers pass False and live until ``close()``.
        """
        self.name = name
        self.task_id = task_id
        self.assets = assets
        self.graph = graph
        self.activity = activity
        self.traffic = traffic
        self.guard = guard
        self.store = store
        self.shell = shell
        self._ephemeral = bool(ephemeral)
        self._closed = False
        self._jobs: dict[str, dict] = {}
        self._shell_session = None
        self._shell_queue = None
        self._pacer = EdrPacer.from_config()
        self._repeats = RepeatDetector(window=16)
        self._listing_noise = ListingNoiseDetector()
        self._fact_store: FactVectorStore | None = None
        self._campaign_fact_store: Any = None
        _host().register_worker(self)

    def rebind(
        self,
        assets: _host().AssetGraph,
        graph: _host().ExplorationGraph,
        activity: _host().ActivityLog,
        traffic: _host().TrafficLog,
        guard: _host().Guard,
        store: _host().TaskStore,
        shell=None,
    ) -> None:
        """Point a pooled worker at the collaborators of the current round.
        Long-lived workers keep identity and shell sessions across rounds;
        each round hands them freshly loaded graph/log views so a stale
        in-memory generation never leaks between rounds.
        """
        self.assets = assets
        self.graph = graph
        self.activity = activity
        self.traffic = traffic
        self.guard = guard
        self.store = store
        self.shell = shell

    def close(self) -> None:
        """Release the worker's shell session and shutdown registration."""
        if self._closed:
            return
        self._closed = True
        try:
            self._close_shell_session()
        except Exception:
            pass
        _host().unregister_worker(self)

    def _prior_steps(self, intent: _host().ExplorationNode) -> tuple[list[str], str]:
        """Return commands already executed for this intent plus a transcript.
        Resume parity: a re-claimed intent (pause/cancel/re-drive) must
        continue where it stopped, not repeat finished tool calls.
        """
        commands: list[str] = []
        lines: list[str] = []
        try:
            records = self.activity.for_intent(intent.node_id)
        except Exception:
            return [], ""
        for record in records:
            kind = str(record.get("kind", ""))
            text = str(record.get("text", ""))
            if kind == "tool":
                command = text.split("] ", 1)[1] if "] " in text else text
                if command and command not in commands:
                    commands.append(command)
                lines.append(f"$ {command}")
            elif kind == "result":
                lines.append(text[:300])
        return commands, "\n".join(lines[-12:])

    def _llm_ready(self) -> bool:
        """Return whether a model backend is available for this task.
        The agentic path is the only path when a model exists. The deterministic
        keyword expansion is a guard for offline labs and tests, not a mode.
        """
        if not _host().live_llm_allowed():
            return False
        try:
            from modules.loop import swarm, swarm_backpressure

            if swarm.enabled() and not swarm_backpressure.llm_allowed():
                return False
        except Exception:
            pass
        try:
            from modules.loop.llm_pool import LlmPool

            chain = _host().task_llm_chain(self.store, self.task_id, role="mutator")
            return bool(chain or LlmPool().members())
        except Exception:
            return False

    def execute(self, intent: _host().ExplorationNode, executor=None, timeout_sec: float = 0.0) -> dict:
        """Run one intent to completion and write facts back."""
        outcome: dict = {
            "intent_id": intent.node_id,
            "worker": self.name,
            "facts": 0,
            "assets": 0,
            "findings": 0,
            "state": "done",
        }
        self._jobs = {}
        self._active_intent = intent
        self._execution_guards = None
        self._guard_fact_keys: set[str] = set()
        self._execution_trip = ""
        self._credit_context = None
        try:
            from modules.loop import credit as _credit

            self._credit_context = _credit.begin_intent(self.task_id, intent.node_id, str(intent.text or ""))
        except Exception:
            self._credit_context = None
        self.activity.emit(
            self.name,
            "start",
            f"claimed intent #{intent.node_id}: {intent.text[:140]}",
            intent_id=intent.node_id,
        )
        budget = _host().Budget(self.store)
        worker_tools = set(_host().ToolCatalog().bindings("worker").get("worker", []))
        if worker_tools and "bash" not in worker_tools:
            self.activity.emit(
                self.name,
                "binding",
                f"bash tool unbound from worker lane; intent #{intent.node_id} blocked",
                intent_id=intent.node_id,
            )
            self.graph.set_state(intent.node_id, "blocked")
            outcome["state"] = "blocked"
            return outcome
        transcripts: list[tuple[str, str]] = []
        retry_state = {"model_errors": 0}
        intercept = _host().InterceptQueue(self.task_id)
        try:
            from modules.harness import gate as _harness_gate

            agentic_allowed = _harness_gate("worker_agentic")
        except Exception:
            agentic_allowed = True
        intent_deadline = (_host()._now() + float(timeout_sec)) if timeout_sec else 0.0
        if self._lazymode_try(intent, outcome, transcripts, executor, budget, deadline=intent_deadline):
            return self._finish(intent, outcome, transcripts, worker_tools)
        deterministic_first = _host()._explicit_action_intent(str(intent.text or "")) or (
            _host()._loop_exploit_first() and _host()._initial_access_intent(str(intent.text or "").lower())
        )
        if deterministic_first:
            self.activity.emit(
                self.name,
                "deterministic-first",
                f"exploitation intent #{intent.node_id}: high-confidence playbook, skipping LLM tiers",
                intent_id=intent.node_id,
            )
        if not deterministic_first:
            text_tool = getattr(self, "_text_tool_try", None)
            prefer_text = False
            try:
                prefer_text = bool(getattr(self, "_prefer_text_tools", lambda: False)())
            except Exception:
                prefer_text = False
            if agentic_allowed and prefer_text and callable(text_tool):
                if text_tool(
                    intent, outcome, transcripts, executor, budget, intercept, retry_state, deadline=intent_deadline
                ):
                    return self._finish(intent, outcome, transcripts, worker_tools)
                if self._agentic_try(
                    intent, outcome, transcripts, executor, budget, intercept, retry_state, deadline=intent_deadline
                ):
                    return self._finish(intent, outcome, transcripts, worker_tools)
            elif agentic_allowed and self._agentic_try(
                intent, outcome, transcripts, executor, budget, intercept, retry_state, deadline=intent_deadline
            ):
                return self._finish(intent, outcome, transcripts, worker_tools)
            if (
                agentic_allowed
                and not prefer_text
                and callable(text_tool)
                and text_tool(
                    intent, outcome, transcripts, executor, budget, intercept, retry_state, deadline=intent_deadline
                )
            ):
                return self._finish(intent, outcome, transcripts, worker_tools)
            self.activity.emit(
                self.name,
                "lazyown-fell-through",
                f"intent #{intent.node_id}: no LLM tier owned the run; deterministic steps and auto_pwn remain available",
                intent_id=intent.node_id,
            )
        prior_commands, prior_text = self._prior_steps(intent)
        deterministic_steps = self._steps_for(intent)
        steps = (
            deterministic_steps
            if deterministic_first
            else self._with_llm_steps(intent, deterministic_steps, prior_text)
        )
        try:
            _intel = _host().mediation_intel()
            _feedback = _host().mediation_feedback()
            _target = self._target_for(intent)
            _stack = _intel.stack_signature(self.assets)
            steps = _feedback.order_steps(steps, _stack)
            for _step in steps[: _host().MAX_WORKER_STEPS]:
                _intel.record_routing_decision(self.task_id, intent.node_id, _step, intent.text, _target, _stack)
        except Exception:
            pass
        if prior_commands:
            fresh = [step for step in steps if step not in prior_commands]
            skipped = len(steps) - len(fresh)
            if skipped:
                self.activity.emit(
                    self.name,
                    "resume",
                    f"intent #{intent.node_id}: resume mode, skipped "
                    f"{skipped} already-executed step(s); "
                    f"{len(fresh)} remain",
                    intent_id=intent.node_id,
                )
            steps = fresh
        executed = self._task_executed_commands()
        if executed:
            fresh = [step for step in steps if step[:200] not in executed]
            dropped = len(steps) - len(fresh)
            if dropped:
                self.activity.emit(
                    self.name,
                    "dedupe",
                    f"intent #{intent.node_id}: skipped {dropped} step(s) already executed for this task",
                    intent_id=intent.node_id,
                )
            steps = fresh
        attempted = self._attempted_families(exclude_intent=int(intent.node_id))
        if attempted and steps:
            fresh = [step for step in steps if _host().action_family(step) not in attempted]
            dropped = len(steps) - len(fresh)
            if dropped:
                self.activity.emit(
                    self.name,
                    "dedupe",
                    f"intent #{intent.node_id}: skipped {dropped} step(s) from families already attempted "
                    f"({', '.join(sorted({_host().action_family(s) for s in steps if _host().action_family(s) in attempted}))})",
                    intent_id=intent.node_id,
                )
            steps = fresh
        if not steps:
            self.graph.set_state(intent.node_id, "exhausted")
            for asset_id in self.graph.anchors_for(intent.node_id):
                self.assets.mark_tested(asset_id)
            self.activity.emit(
                self.name,
                "settle",
                f"intent #{intent.node_id} resumed with no new steps -> exhausted",
                intent_id=intent.node_id,
            )
            outcome["state"] = "exhausted"
            outcome["resumed"] = True
            return outcome
        skipped_tools: set[str] = set()
        os_skipped = 0
        deadline = intent_deadline
        for index, command in enumerate(steps[: _host().MAX_WORKER_STEPS], start=1):
            trailing = 0
            for prev_command, _prev_output in reversed(transcripts):
                if prev_command == command:
                    trailing += 1
                else:
                    break
            if trailing >= 2:
                self.activity.emit(
                    self.name,
                    "loop-guard",
                    f"intent #{intent.node_id} repeating '{command[:120]}' "
                    f"({trailing + 1}x consecutive); settling instead of burning steps",
                    intent_id=intent.node_id,
                )
                try:
                    from modules.lazy_engine import LlmPool
                    from modules.lazy_roles import role_prompt as _sage_prompt

                    pool = LlmPool()
                    chain = _host().task_llm_chain(self.store, self.task_id)
                    if pool.members() or chain:
                        try:
                            from modules.loop import loop_prompts as _loop_prompts

                            advice_suffix = _loop_prompts.effective("worker_alternative_advice")
                        except Exception:
                            advice_suffix = ""
                        advice = (
                            pool.complete(
                                _sage_prompt(
                                    "sage",
                                    f"intent: {intent.text[:200]}",
                                    f"repeated {trailing + 1}x with no progress: {command[:200]}",
                                )
                                + (" " + advice_suffix if advice_suffix else " Reply with one alternative approach."),
                                max_tokens=120,
                                members=chain or None,
                                task_id=self.task_id,
                                role="mutator",
                            )
                            or ""
                        )
                        if advice.strip():
                            self.activity.emit(self.name, "mentor", advice.strip()[:500], intent_id=intent.node_id)
                except Exception:
                    pass
                self._settle_partial(intent, transcripts, reason="repetition")
                outcome["state"] = "exhausted"
                break
            if deadline and _host()._now() >= deadline:
                self.activity.emit(
                    self.name,
                    "timeout",
                    f"intent #{intent.node_id} timed out at step {index}; settling partial",
                    intent_id=intent.node_id,
                )
                self.activity.emit(
                    self.name, "settle", _host().settlement_prompt("worker", "timeout"), intent_id=intent.node_id
                )
                self._settle_partial(intent, transcripts, reason="timeout")
                _host().RuntimeTracker(self.store).abort(
                    self.task_id,
                    "timeout",
                    f"intent #{intent.node_id} step {index} in-flight: {command[:160]}",
                )
                outcome["state"] = "stopped"
                break
            if (self.store.get(self.task_id) or {}).get("status") == "paused":
                self.graph.set_state(intent.node_id, "pending")
                self.activity.emit(
                    self.name,
                    "pause",
                    f"intent #{intent.node_id} yielded on pause (cancel, re-queue)",
                    intent_id=intent.node_id,
                )
                _host().RuntimeTracker(self.store).abort(
                    self.task_id, "paused", f"intent #{intent.node_id} step {index}"
                )
                outcome["state"] = "stopped"
                return outcome
            if self.store.killed(self.task_id, intent.node_id):
                self.graph.set_state(intent.node_id, "stopped")
                self.activity.emit(self.name, "kill", f"intent #{intent.node_id} terminated", intent_id=intent.node_id)
                outcome["state"] = "stopped"
                return outcome
            if self.store.expired(self.task_id):
                self.activity.emit(
                    self.name,
                    "timeout",
                    f"intent #{intent.node_id} wall-clock expired; settling {len(transcripts)} partial steps",
                    intent_id=intent.node_id,
                )
                self.activity.emit(
                    self.name, "settle", _host().settlement_prompt("worker", "timeout"), intent_id=intent.node_id
                )
                self._settle_partial(intent, transcripts, reason="timeout")
                outcome["state"] = "stopped"
                break
            if not budget.check(self.task_id)["ok"]:
                self.graph.set_state(intent.node_id, "pending")
                self.activity.emit(
                    self.name,
                    "budget",
                    f"intent #{intent.node_id} yielded: {budget.check(self.task_id)['reason']}",
                    intent_id=intent.node_id,
                )
                _host().RuntimeTracker(self.store).abort(self.task_id, "budget", budget.check(self.task_id)["reason"])
                outcome["state"] = "blocked"
                return outcome
            steer = self.store.steer_for(self.task_id, intent.node_id)
            if steer:
                self.activity.emit(self.name, "steer", f"course correction: {steer}", intent_id=intent.node_id)
                self.store.clear_steer(self.task_id, intent.node_id)
            os_allowed, os_reason = self._os_gate(intent, command)
            if not os_allowed:
                os_skipped += 1
                self.activity.emit(
                    self.name,
                    "os-gate",
                    f"skipped {command[:120]}: {os_reason}",
                    intent_id=intent.node_id,
                )
                continue
            quiet = self._pacer.quieten(command)
            if quiet != command:
                self.activity.emit(
                    self.name,
                    "pacing",
                    f"defense-aware downgrade: {command[:80]} -> {quiet[:80]} ({self._pacer.signal})",
                    intent_id=intent.node_id,
                )
                command = quiet
            step_started = _host()._now()
            with _host()._TARGET_LIMITER.slot(self._target_for(intent)):
                output, status, detail = self._guard_step(intent, command, executor, budget, intercept, retry_state)
            step_duration = max(0.0, _host()._now() - step_started)
            try:
                self._pacer.observe(command, step_duration, output)
                self._pacer.decay()
            except Exception:
                pass
            if status == "blocked":
                outcome["state"] = "blocked"
                continue
            if status == "skipped":
                skipped_tools.add(detail)
                continue
            transcripts.append((command, output))
            self._learn_os(intent, command, output)
            self._absorb_reaction(intent, command, output)
            try:
                self._repeats.record(command)
            except Exception:
                pass
            if self._repeats.stuck:
                self.activity.emit(
                    self.name,
                    "stalled",
                    f"worker {self.name} observed {self._repeats.describe()} "
                    f"over {len(self._repeats.last_commands())} executed step(s) with no progress; "
                    "pausing for operator review",
                    intent_id=intent.node_id,
                )
                self.activity.emit(
                    self.name, "settle", _host().settlement_prompt("worker", "stalled"), intent_id=intent.node_id
                )
                self._settle_partial(intent, transcripts, reason="stalled")
                outcome["state"] = "exhausted"
                break
            if self._listing_noise.observe(command, output):
                self.activity.emit(
                    self.name,
                    "stalled",
                    f"worker {self.name} step {command[:80]!r} produced a listing-only wall "
                    f"({len(output.splitlines())} line(s), no intel); pausing for operator review",
                    intent_id=intent.node_id,
                )
                self.activity.emit(
                    self.name, "settle", _host().settlement_prompt("worker", "stalled"), intent_id=intent.node_id
                )
                self._settle_partial(intent, transcripts, reason="stalled")
                outcome["state"] = "exhausted"
                break
            if self._execution_trip:
                self.activity.emit(
                    self.name,
                    "settle",
                    _host().settlement_prompt("worker", "stalled"),
                    intent_id=intent.node_id,
                )
                self._settle_partial(intent, transcripts, reason="execution-guard")
                outcome["state"] = "exhausted"
                break
            delay = self._pacer.inter_step_delay()
            try:
                from modules.loop import risk_budget

                pacing = risk_budget.phase_pacing(self.task_id, intent.text)
                delay = max(delay, float(pacing.get("wait_sec", 0.0) or 0.0))
            except Exception:
                pass
            if delay > 0:
                self.activity.emit(
                    self.name,
                    "pacing",
                    f"inserting {delay:.1f}s quiet period after {command[:80]} ({self._pacer.signal})",
                    intent_id=intent.node_id,
                )
                time.sleep(delay)
        if not transcripts and os_skipped and os_skipped >= len(steps[: _host().MAX_WORKER_STEPS]):
            self.graph.set_state(intent.node_id, "blocked")
            self.activity.emit(
                self.name,
                "os-gate",
                f"intent #{intent.node_id} fully OS-mismatched; blocked for operator review",
                intent_id=intent.node_id,
            )
            outcome["state"] = "blocked"
            return outcome
        return self._finish(intent, outcome, transcripts, worker_tools, skipped_tools)

    def _finish(
        self,
        intent: _host().ExplorationNode,
        outcome: dict,
        transcripts: list[tuple[str, str]],
        worker_tools: set[str],
        skipped_tools: set[str] | None = None,
    ) -> dict:
        """Shared closing: writeback, state and coverage for both paths."""
        for entry in self._jobs.values():
            if entry.get("done") and entry.get("result") is not None:
                transcripts.append((str(entry.get("command", "")), str(entry.get("result", ""))[:4000]))
        if self._ephemeral:
            self._close_shell_session()
        if outcome["state"] == "done" and not transcripts:
            outcome["state"] = "blocked"
        if skipped_tools:
            outcome["skipped_tools"] = sorted(skipped_tools)
        if worker_tools and "fact" not in worker_tools:
            wrote = {"facts": 0, "assets": 0, "findings": 0}
        else:
            wrote = self._writeback(intent, transcripts, allow_finding=("finding" in worker_tools))
        _host().record_worker_traces(
            task_id=self.task_id,
            worker=self.name,
            intent_id=int(intent.node_id),
            transcripts=transcripts,
            state=str(outcome.get("state", "")),
        )
        outcome["facts"] += wrote["facts"]
        outcome["assets"] += wrote["assets"]
        outcome["findings"] += wrote["findings"]
        if outcome["state"] == "done" and wrote["facts"] == 0 and wrote["findings"] == 0:
            outcome["state"] = "exhausted"
            self.activity.emit(
                self.name,
                "settle",
                f"intent #{intent.node_id} explored but persisted nothing -> exhausted",
                intent_id=intent.node_id,
            )
        self.graph.set_state(intent.node_id, outcome["state"])
        _telemetry = _host().mediation_telemetry()
        if _telemetry is not None:
            try:
                _telemetry.record_outcome_quality(
                    self.name,
                    intent.text,
                    outcome["facts"],
                    outcome["findings"],
                )
            except Exception:
                pass
        try:
            _intel = _host().mediation_intel()
            _stack = _intel.stack_signature(self.assets)
            for _cmd, _out in transcripts:
                _intel.record_routing_outcome(
                    self.task_id,
                    intent.node_id,
                    _cmd,
                    outcome["state"],
                    outcome.get("facts", 0),
                    outcome.get("findings", 0),
                    _stack,
                )
        except Exception:
            pass
        for asset_id in self.graph.anchors_for(intent.node_id):
            self.assets.mark_tested(asset_id)
        self._active_intent = None
        self.activity.emit(
            self.name,
            "finish",
            f"intent #{intent.node_id} -> {outcome['state']} "
            f"facts={outcome['facts']} findings={outcome['findings']} "
            f"steps={len(transcripts)}",
            intent_id=intent.node_id,
        )
        try:
            _credit_ctx = getattr(self, "_credit_context", None)
            if _credit_ctx:
                from modules.loop import credit as _credit

                _after_snapshot = _credit.snapshot_world()
                try:
                    from modules.loop import plan_contract as _plan_contract

                    _effect_verdict = _plan_contract.verify_effects(
                        self.task_id,
                        intent,
                        _credit_ctx.get("snapshot") or {},
                        _after_snapshot,
                    )
                    _replan = _plan_contract.replan_hint(_effect_verdict)
                    if _replan:
                        self.graph.add_node("hint", _replan, state="pending", meta={"source": "plan_contract"})
                        self.activity.emit(self.name, "replan", _replan[:200], intent_id=intent.node_id)
                except Exception:
                    pass
                _credit.finish_intent(_credit_ctx, outcome=outcome, transcripts=transcripts)
                self._credit_context = None
        except Exception:
            pass
        if self._ephemeral:
            _host().unregister_worker(self)
        return outcome

    def _target_for(self, intent: _host().ExplorationNode) -> str:
        """Resolve concrete target for scope enforcement.
        An intent can be anchored to an asset left over from a previous
        engagement (the asset graph is global). Returning that stale anchor
        would make every command target a host outside this task's scope and
        get blocked. Only an anchor that passes the task scope is honored;
        otherwise the target falls back to the task's own scope.
        """
        for asset_id in self.graph.anchors_for(intent.node_id):
            asset = self.assets.get(asset_id)
            if asset is None:
                continue
            value = str(asset.value)
            allowed, _reason = _host().scope_allows_target(self.task_id, self.store, value)
            if allowed:
                return value
        return _host().resolve_target(self.task_id, self.store, self.graph)

    def _turbo_enabled(self) -> bool:
        """Return whether this task auto-approves pending intercepts.

        Returns:
            True only when the task record carries ``turbo: true``.
        """
        try:
            return bool((self.store.get(self.task_id) or {}).get("turbo"))
        except Exception:
            return False

    def _guard_step(
        self,
        intent: _host().ExplorationNode,
        command: str,
        executor,
        budget: _host().Budget,
        intercept: _host().InterceptQueue,
        retry_state: dict,
    ) -> tuple[str, str, str]:
        """Run one guarded step and feed its result to the execution guards.

        Args:
            intent: Intent being executed.
            command: Command line.
            executor: Command executor.
            budget: Task budget.
            intercept: Approval queue.
            retry_state: Per-run retry counters.

        Returns:
            ``(output, status, detail)`` from the guarded step.
        """
        output, status, detail = self._guard_step_inner(intent, command, executor, budget, intercept, retry_state)
        self._observe_execution_guards(
            intent,
            command,
            output if str(output or "").strip() else str(detail or ""),
            failed=status in ("blocked", "error")
            or (status == "skipped" and str(detail or "") not in ("os-mismatch", "sudo")),
        )
        return output, status, detail

    def _observe_execution_guards(
        self, intent: _host().ExplorationNode, command: str, output: str, failed: bool = False
    ) -> None:
        """Feed one execution into the poll/fail detectors and record a trip.

        Args:
            intent: Intent being executed.
            command: Executed command line.
            output: Captured output or refusal reason.
            failed: Whether the execution failed.
        """
        if getattr(self, "_execution_trip", ""):
            return
        guards = getattr(self, "_execution_guards", None)
        if guards is None:
            from modules.loop.execution_guards import ExecutionGuards

            guards = ExecutionGuards.from_config()
            self._execution_guards = guards
        event = guards.observe_command(command, output, failed)
        if not event:
            return
        reason = f"{event['reason']} ({event['tool']} x{event['count']})"
        self._record_guard_fact(intent, event, command)
        if guards.shadow or self._turbo_enabled():
            self.activity.emit(
                self.name,
                "guard-shadow",
                f"execution guard observed (shadow): {reason}; not stopping after {command[:160]}",
                intent_id=intent.node_id,
            )
            return
        self._execution_trip = reason
        self.activity.emit(
            self.name,
            str(event["reason"]),
            f"execution guard tripped: {reason}; stopping instead of repeating {command[:160]}",
            intent_id=intent.node_id,
        )

    def _record_guard_fact(self, intent: _host().ExplorationNode, event: dict, command: str) -> None:
        """Persist one guard trip as an observed fact, once per reason/count.

        Args:
            intent: Intent whose execution tripped the guard.
            event: Detector event mapping (``reason``, ``tool``, ``count``).
            command: Repeated command line.
        """
        key = f"{event.get('reason')}:{event.get('count')}"
        seen = getattr(self, "_guard_fact_keys", None)
        if seen is None:
            seen = set()
            self._guard_fact_keys = seen
        if key in seen:
            return
        seen.add(key)
        try:
            node = self.graph.add_node(
                "fact",
                f"execution guard tripped: {event['reason']} ({event['tool']} x{event['count']})"[:600],
                state="done",
                meta={
                    "agent": True,
                    "intent": intent.node_id,
                    "source": "execution_guard",
                    "evidence": f"repeated: {str(command)[:200]}",
                },
            )
            self.graph.add_edge(intent.node_id, node.node_id, "yields")
        except Exception:
            return

    def _guard_step_inner(
        self,
        intent: _host().ExplorationNode,
        command: str,
        executor,
        budget: _host().Budget,
        intercept: _host().InterceptQueue,
        retry_state: dict,
    ) -> tuple[str, str, str]:
        """One command through scope → deny → preflight → guard → ask → run.

        Shared by the deterministic step loop and the agentic tool runner
        so both take the exact same safety path and audit trail.

        Returns:
            ``(output, status, detail)`` where status is ``ok`` with the
            command output, ``blocked`` with the reason, or ``skipped``
            with the missing binary name.
        """
        resolved_surface = str(retry_state.pop("_surface", "") or "") if isinstance(retry_state, dict) else ""
        command = _host().strip_framework_prefix(command)
        command = self._sanitize_step(intent, command)
        if resolved_surface and resolved_surface != "auto":
            from modules.loop.command_surface import resolve_for_step

            command, resolved_surface, refusal = resolve_for_step(command, resolved_surface)
            if refusal:
                self.activity.emit(self.name, "block", f"surface: {refusal[:200]}", intent_id=intent.node_id)
                self._audit_blocked("surface", refusal, command, intent)
                return "", "blocked", refusal
        else:
            resolved_surface = ""
        if _host().looks_like_prose(command):
            self.activity.emit(
                self.name,
                "block",
                f"rejected non-command (model prose, not executed): {command[:120]}",
                intent_id=intent.node_id,
            )
            self._audit_blocked("prose", "model prose is not a command", command, intent)
            return "", "blocked", "prose"
        listing_reason = listing_forbidden(command)
        if listing_reason:
            self.activity.emit(
                self.name,
                "block",
                f"listing-policy: {command[:120]}",
                intent_id=intent.node_id,
            )
            self._audit_blocked("listing", listing_reason, command, intent)
            return "", "blocked", "listing-policy"
        target = self._target_for(intent)
        host_refusal = self._host_command_refusal(intent, command, target)
        if host_refusal:
            self.activity.emit(
                self.name,
                "host-exec",
                f"local-command guard: {host_refusal[:220]}",
                intent_id=intent.node_id,
            )
            self._audit_blocked("host-exec", host_refusal, command, intent)
            return "", "blocked", "host-command"
        if target and _host()._is_host_like_target(target) and not self._scope_allows_target(target):
            self.activity.emit(
                self.name,
                "block",
                f"scope-enforce: target {target} outside authorized scope",
                intent_id=intent.node_id,
            )
            self._audit_blocked("scope", f"target {target} outside authorized scope", command, intent)
            return "", "blocked", "scope"
        if not self._command_in_scope(command):
            self.activity.emit(
                self.name,
                "block",
                f"scope-enforce: embedded host or network outside authorized scope: {command[:160]}",
                intent_id=intent.node_id,
            )
            self._audit_blocked("scope", "embedded host or network outside authorized scope", command, intent)
            return "", "blocked", "scope"
        command, downgrade_note = self._downgrade_privileged(command, target)
        if downgrade_note:
            self.activity.emit(
                self.name,
                "capability",
                downgrade_note,
                intent_id=intent.node_id,
            )
        os_allowed, os_reason = self._os_gate(intent, command)
        if not os_allowed:
            self.activity.emit(
                self.name,
                "os-gate",
                f"os-enforce: {os_reason}: {command[:160]}",
                intent_id=intent.node_id,
            )
            self._audit_blocked("os", os_reason, command, intent)
            return "", "skipped", "os-mismatch"
        denied = self._denied(command)
        if denied:
            self.activity.emit(
                self.name,
                "block",
                f"blocked by worker deny constraint '{denied}': {command[:160]}",
                intent_id=intent.node_id,
            )
            self._audit_blocked("deny", f"worker deny constraint '{denied}'", command, intent)
            return "", "blocked", denied
        memory = self._failure_memory()
        if memory is not None and target:
            base = memory.base_of(command)
            if base and memory.is_blocked(target, base):
                self.activity.emit(
                    self.name,
                    "block",
                    f"failure memory: '{base}' exhausted attempts for {target}; skipped",
                    intent_id=intent.node_id,
                )
                self._audit_blocked("failure_memory", f"'{base}' exhausted attempts for {target}", command, intent)
                return "", "skipped", f"failure memory: {base}"
        sudo_ok, sudo_reason = self._sudo_guard(intent, command)
        if not sudo_ok:
            self.activity.emit(
                self.name,
                "block",
                f"sudo unavailable for this unattended step: {command[:140]}",
                intent_id=intent.node_id,
            )
            self._audit_blocked("sudo", sudo_reason, command, intent)
            return "", "skipped", sudo_reason
        gap = self._missing_tool(command)
        if gap:
            covered = any(n.meta.get("capability_gap") == gap for n in self.graph.list("fact"))
            if not covered:
                self.graph.add_node(
                    "fact",
                    f"tooling gap: '{gap}' is not installed; skipped: {command[:160]}",
                    state="done",
                    meta={"capability_gap": gap, "intent": intent.node_id},
                )
            self.activity.emit(
                self.name,
                "capability",
                f"skip step, '{gap}' not installed: {command[:140]}",
                intent_id=intent.node_id,
            )
            return "", "skipped", gap
        if not _host().plausible_command(command):
            self.activity.emit(
                self.name,
                "capability",
                f"skip implausible command (unknown flags): {command[:140]}",
                intent_id=intent.node_id,
            )
            return "", "skipped", "unknown flags"
        decision = self.guard.check("Bash", command, source="worker", intent_id=intent.node_id)
        self.activity.emit(
            self.name,
            "tool",
            f"[{decision['action']}] {command[:200]}",
            intent_id=intent.node_id,
            tool_use_id=str(decision.get("tool_use_id", "")),
        )
        risk = decision.get("risk") if isinstance(decision.get("risk"), dict) else None
        if risk and (risk.get("signals") or str(decision.get("action", "")) != "allow"):
            signal_ids = ",".join(str(item.get("id", "")) for item in (risk.get("signals") or [])[:5])
            self.activity.emit(
                self.name,
                "risk",
                f"level={risk.get('risk_level', 'none')} action={risk.get('action', 'allow')} "
                f"confidence={risk.get('confidence', 0.0)} signals={signal_ids or 'none'}",
                intent_id=intent.node_id,
                tool_use_id=str(decision.get("tool_use_id", "")),
            )
            if str(risk.get("action", "")).lower() in ("pause", "quarantine", "deny", "block"):
                try:
                    from modules import notification_hub

                    notification_hub.dispatch_event(
                        "risk_block",
                        f"runtime guard {risk.get('action', 'block')} on {self.task_id}",
                        f"command={command[:200]} signals={signal_ids or 'none'}",
                        severity="critical" if str(risk.get("action", "")).lower() == "quarantine" else "high",
                        task_id=self.task_id,
                    )
                except Exception:
                    pass
        detection: dict = {}
        try:
            _telemetry = _host().mediation_telemetry()
            detection = (_telemetry.annotate_detection(command) or {}) if _telemetry is not None else {}
        except Exception:
            detection = {}
        detection_prob = float(detection.get("probability", 0.0) or 0.0)
        if detection_prob:
            self.activity.emit(
                self.name,
                "detection",
                f"oracle p={detection_prob:.2f} sigma={','.join(detection.get('sigma_names', [])[:3])}",
                intent_id=intent.node_id,
                tool_use_id=str(decision.get("tool_use_id", "")),
            )
        opsec: dict = {}
        try:
            _telemetry = _host().mediation_telemetry()
            opsec = (
                _telemetry.assess_opsec(command, rhost=target, oracle_prior=detection_prob) or {}
                if _telemetry is not None
                else {}
            )
        except Exception:
            opsec = {}
        opsec_gate = str(opsec.get("gate", "") or "")
        if opsec_gate and opsec_gate != "allow":
            self.activity.emit(
                self.name,
                "opsec",
                f"[{opsec_gate}] noise={opsec.get('noise', 0)} {str(opsec.get('explanation', ''))[:160]}",
                intent_id=intent.node_id,
                tool_use_id=str(decision.get("tool_use_id", "")),
            )
        if opsec_gate == "block":
            self.activity.emit(
                self.name,
                "block",
                f"opsec-gate: {str(opsec.get('explanation', 'noise threshold exceeded'))[:160]}",
                intent_id=intent.node_id,
                tool_use_id=str(decision.get("tool_use_id", "")),
            )
            self._audit_blocked("opsec", opsec.get("explanation", "noise threshold exceeded"), command, intent)
            return "", "blocked", "opsec-gate"
        if decision["action"] == "deny":
            self.activity.emit(
                self.name,
                "block",
                decision.get("reason", "denied"),
                intent_id=intent.node_id,
                tool_use_id=str(decision.get("tool_use_id", "")),
            )
            self._audit_blocked("guard", decision.get("reason", "denied"), command, intent)
            return "", "blocked", str(decision.get("reason", "denied"))
        needs_confirm = decision["action"] == "ask" or opsec_gate == "confirm"
        confirm_reason = str(
            decision.get("reason", "ask") if decision["action"] == "ask" else opsec.get("explanation", "opsec noise")
        )
        if needs_confirm and not decision.get("human_only") and not self._auto_approve(command):
            bypassed = False
            try:
                from modules.loop.destructive import bypass_confirmation

                bypassed = bypass_confirmation(command, self.task_id, store=getattr(self, "store", None))
            except Exception:
                bypassed = False
            if bypassed:
                self.activity.emit(
                    self.name,
                    "intercept",
                    f"confirm_destructive disabled: {command[:160]} ({confirm_reason[:120]})",
                    intent_id=intent.node_id,
                    tool_use_id=str(decision.get("tool_use_id", "")),
                )
                needs_confirm = False
        if needs_confirm and not decision.get("human_only") and not self._auto_approve(command):
            if self._turbo_enabled() and not decision.get("human_only"):
                self.activity.emit(
                    self.name,
                    "intercept",
                    f"turbo approved: {command[:160]} ({confirm_reason[:120]})",
                    intent_id=intent.node_id,
                    tool_use_id=str(decision.get("tool_use_id", "")),
                )
            else:
                pending = intercept.request(
                    "Bash",
                    command,
                    confirm_reason,
                    tool_use_id=str(decision.get("tool_use_id", "")),
                )
                self.activity.emit(
                    self.name,
                    "intercept",
                    f"ask #{pending['id']}: {command[:160]} (decide via lazy_guard approve|deny)",
                    intent_id=intent.node_id,
                    tool_use_id=str(decision.get("tool_use_id", "")),
                )
                verdict = intercept.wait(
                    pending["id"],
                    timeout_sec=_host().INTERCEPT_TIMEOUT_SEC,
                    turbo=None if decision.get("human_only") else self._turbo_enabled,
                )
                if verdict != "approved":
                    self.activity.emit(
                        self.name,
                        "block",
                        f"needs approval: {confirm_reason}",
                        intent_id=intent.node_id,
                        tool_use_id=str(decision.get("tool_use_id", "")),
                    )
                    self._audit_blocked("approval", f"needs approval: {confirm_reason}", command, intent)
                    return "", "blocked", f"needs approval: {confirm_reason}"
        from modules import loop_audit as _loop_audit

        with _loop_audit.step_context(
            task_id=self.task_id,
            worker=self.name,
            intent=intent.node_id,
            tool_use_id=str(decision.get("tool_use_id", "")),
            judge_action=decision.get("action", ""),
            judge_source=str(decision.get("source", "") or ""),
            judge_reason=decision.get("reason", ""),
            opsec_gate=opsec_gate,
            detection_prob=detection_prob,
            step=str(intent.text or ""),
        ):
            if resolved_surface != "shell":
                chained = self._run_chained(intent, command, executor, budget, intercept, retry_state)
                if chained is not None:
                    return chained
            output = self._run(command, executor, surface=resolved_surface)
            budget.record_toolcall(self.task_id, intent.node_id, intent.meta.get("lease_token"))
            try:
                from modules.outcome_attribution import classify as _classify

                verdict_post = _classify(output)
                if verdict_post in ("blocked", "error"):
                    self.activity.emit(
                        self.name,
                        "post-signal",
                        f"post-signal {verdict_post} (observed, not enforced): {command[:120]}",
                        intent_id=intent.node_id,
                    )
            except Exception:
                pass
            _retry_policy = _host().model_error_policy()
            if output.startswith("execution failed:") and retry_state["model_errors"] < int(_retry_policy["retries"]):
                retry_state["model_errors"] += 1
                delay = _host().model_error_backoff(retry_state["model_errors"])
                self.activity.emit(
                    self.name,
                    "retry",
                    f"transient failure, retry {retry_state['model_errors']}/{_retry_policy['retries']} "
                    f"in {delay:.1f}s",
                    intent_id=intent.node_id,
                )
                time.sleep(delay)
                output = self._run(command, executor, surface=resolved_surface)
                budget.record_toolcall(self.task_id, intent.node_id, intent.meta.get("lease_token"))
            if output.startswith("execution failed:") and target:
                try:
                    memory.record_failure(target, "bash", command)
                except Exception:
                    pass
            if _host()._sudo_unavailable(output):
                self.activity.emit(
                    self.name,
                    "block",
                    f"sudo unavailable for this unattended step: {command[:140]}",
                    intent_id=intent.node_id,
                )
                self._audit_blocked("sudo", "sudo unavailable in unattended mode", command, intent)
                return "", "skipped", "sudo"
        self.traffic.record(
            "bash",
            command,
            output,
            {
                "worker": self.name,
                "intent": intent.node_id,
                "tool_use_id": str(decision.get("tool_use_id", "")),
                "detection_prob": detection_prob,
                "opsec_noise": int(opsec.get("noise", 0) or 0),
            },
        )
        self._publish_shell_proof(intent, target, command, output)
        self.activity.emit(
            self.name,
            "result",
            output[:1500],
            intent_id=intent.node_id,
            tool_use_id=str(decision.get("tool_use_id", "")),
        )
        _telemetry = _host().mediation_telemetry()
        if _telemetry is not None:
            try:
                _telemetry.record_step(self.task_id, self.name, command, output, detection_prob)
            except Exception:
                pass
        return output, "ok", ""

    def _audit_blocked(self, source: str, reason: str, command: str, intent: _host().ExplorationNode) -> None:
        """Record one gate-blocked step in the loop audit timeline.

        Args:
            source: Gate family (surface, prose, listing, scope, os, deny,
                failure_memory, sudo, guard, opsec, approval).
            reason: Why the step never ran.
            command: The blocked command.
            intent: Step intent node.
        """
        try:
            from modules import loop_audit

            audit = loop_audit.audit_for(self.task_id)
            if audit is not None:
                audit.blocked(
                    source,
                    reason,
                    command=command,
                    worker=self.name,
                    intent=intent.node_id,
                )
        except Exception:
            pass

    def _run_chained(
        self,
        intent: _host().ExplorationNode,
        command: str,
        executor,
        budget: _host().Budget,
        intercept: _host().InterceptQueue,
        retry_state: dict,
    ) -> tuple[str, str, str] | None:
        """Delegate ``apt_chain`` decisions to the stepwise chain executor.

        Args:
            intent: Executed intent node.
            command: Command line (checked for the apt_chain prefix).
            executor: Worker executor callable for leaf commands.
            budget: Loop budget tracker.
            intercept: Worker intercept queue.
            retry_state: Worker retry state.

        Returns:
            The guarded outcome of the stepwise chain run, or None when
            the command is not a chain decision or must fall through to
            the whole-chain verb path.
        """
        try:
            from modules.chain_loop import is_chain_command, run_chain_stepwise
        except Exception:
            return None
        if not is_chain_command(command):
            return None
        return run_chain_stepwise(self, intent, command, executor, budget, intercept, retry_state)

    def _publish_shell_proof(self, intent: _host().ExplorationNode, target: str, command: str, output: str) -> bool:
        """Publish one exploit outcome when a step output proves a live shell.

        Uses the canonical detector (:func:`modules.atomic_exploit_bridge.shell_output_evidence`)
        as the one shell-evidence contract, so the kill-chain sink can
        advance the phase and host state and the strategic selectors —
        atomic emulation, apt chains — become reachable inside the loop. A
        scan-only verb (:func:`modules.atomic_exploit_bridge.is_scan_only_verb`)
        can never own a shell, so a shell marker inside its banner output is
        treated as a captured service fingerprint and never fabricates a
        foothold: an nmap ``-sV`` that echoes a backdoor's ``root@host:/#``
        prompt no longer announces a phantom shell.

        Args:
            intent: Executed intent node.
            target: Task target address.
            command: Executed command line.
            output: Captured command output.

        Returns:
            True when an exploit event was published.
        """
        if not target:
            return False
        try:
            from modules.atomic_exploit_bridge import is_scan_only_verb, shell_output_evidence

            if not shell_output_evidence((output or "")[:5000]):
                return False
            scan_only = is_scan_only_verb(command)
        except Exception:
            return False
        if scan_only:
            try:
                self.activity.emit(
                    self.name,
                    "scan-banner",
                    f"shell-like banner in scan output ignored (not a live session): {command[:120]}",
                    intent_id=int(intent.node_id),
                )
            except Exception:
                pass
            return False
        try:
            from modules.outcome_bus import record_event

            record_event(
                kind="exploit",
                target=target,
                host=target,
                task_id=self.task_id,
                intent_id=int(intent.node_id),
                title="shell evidence in loop step",
                description=f"loop step output carries interactive-shell evidence ({command[:120]})",
                severity="critical",
                success=True,
                shell=True,  # nosec B604 - event metadata boolean, not subprocess
                source="lazy_loop",
                command=command[:400],
                output=(output or "")[:1500],
                metadata={"worker": self.name},
            )
            _host().ActivityLog(self.task_id).emit(
                "exploit",
                "shell",
                f"interactive shell obtained on {target} via {command[:120]}; beacon handoff dispatched",
                intent_id=int(intent.node_id),
            )
            return True
        except Exception:
            return False

    def _settle_partial(
        self, intent: _host().ExplorationNode, transcripts: list[tuple[str, str]], reason: str = "timeout"
    ) -> None:
        """Bounded LLM wrap-up turning partial work into one fact.

        Port of the settlement phase: when budget cuts an agent mid-run
        the model gets one last bounded turn to write back what it
        learned. Without a pool the deterministic transcript fact from
        ``_writeback`` still lands, so this never blocks progress. The
        operator-facing terminal hint is emitted first so the trace
        always explains the disposition even when no LLM pool is bound.
        """
        hint = _host().terminal_hint(reason)
        if hint:
            self.activity.emit(self.name, "disposition", hint, intent_id=intent.node_id)
        try:
            from modules.loop.llm_pool import LlmPool

            pool = LlmPool()
            chain = _host().task_llm_chain(self.store, self.task_id)
            if not pool.members() and not chain:
                return
            tail = "\n".join(f"$ {cmd}\n{out[:600]}" for cmd, out in transcripts[-4:])
            try:
                from modules.loop import loop_prompts

                prompt = loop_prompts.effective(
                    "worker_settlement",
                    {
                        "Settlement": _host().settlement_prompt("worker", reason),
                        "Intent": intent.text[:300],
                        "Transcript": tail[:2000],
                    },
                )
            except Exception:
                prompt = (
                    _host().settlement_prompt("worker", reason)
                    + f"\nIntent: {intent.text[:300]}\nRecent transcript:\n{tail[:2000]}\n"
                    "Reply with at most 5 short bullet lines: facts observed, "
                    "what remains untested, recommended next intent."
                )
            reply = pool.complete(prompt, max_tokens=300, members=chain or None, task_id=self.task_id, role="verifier") or ""
            if not reply.strip():
                return
            node = self.graph.add_node(
                "fact",
                f"settlement ({reason}) intent #{intent.node_id}: {_host()._strip_settlement_headers(reply)[:500]}",
                state="done",
                meta={"settlement": True, "intent": intent.node_id, "reason": reason},
            )
            self.graph.add_edge(intent.node_id, node.node_id, "yields")
            self.activity.emit(self.name, "settlement", node.text[:400], intent_id=intent.node_id)
        except Exception:
            return

    def _delta_sink(self, intent_id: int = 0):
        """Return a throttled callback that forwards model text to the trace.

        Deltas arrive per token; the shared sink batches them so the
        activity log shows the real streamed text without flooding the
        trace, and the operator can read the model as it answers.

        Args:
            intent_id: Intent charged with the model call.

        Returns:
            Callable ``on_delta`` sink with a ``flush`` method.
        """
        from modules.loop.model_stream import ModelDeltaSink

        return ModelDeltaSink(lambda text: self.activity.emit(self.name, "stream", text, intent_id=intent_id))

    def _sanitize_step(self, intent: _host().ExplorationNode, command: str) -> str:
        """Repair one LLM step and report any normalization in the activity log."""
        target = self._target_for(intent)
        repaired, reason = _host().repair_worker_command(command, target)
        if reason:
            self.activity.emit(
                self.name,
                "sanitize",
                f"{reason}: {command[:140]}",
                intent_id=intent.node_id,
            )
            _host()._record_deviation(
                f"loop:{self.task_id}",
                planned=command,
                actual=repaired,
                reason=reason,
                source="loop:sanitize",
            )
        return repaired

    def _auto_bind_body_hits(self, finding: _host().ExplorationNode, seed: str) -> int:
        """Bind recorder exchanges whose bodies match the finding evidence.

        Two distinctive tokens from the evidence drive a proxy body
        search; hits already ingested into the task traffic log are
        attached as supporting evidence, so a finding carries the actual
        request/response pair and not just the command line.
        """
        try:
            from modules import lazy_proxy as _proxy

            recorder = _proxy.get_proxy().recorder()
        except Exception:
            return 0
        if recorder is None:
            return 0
        tokens = [token for token in re.findall(r"[A-Za-z0-9_.:/-]{6,}", seed or "") if "://" not in token][:2]
        if not tokens:
            return 0
        by_exchange = {
            str((row.get("meta") or {}).get("exchange_id", "")): str(row.get("digest", ""))
            for row in self.traffic.read(2000)
        }
        by_exchange.pop("", None)
        if not by_exchange:
            return 0
        bound = 0
        for token in tokens:
            try:
                hits = recorder.search_body(token, limit=5)
            except Exception:
                continue
            for hit in hits:
                digest = by_exchange.get(str(hit.get("exchange_id", "")))
                if not digest:
                    continue
                try:
                    snippet = recorder.read_body(str(hit.get("exchange_id", "")), part="resp", length=120).get(
                        "data", ""
                    )
                except Exception:
                    snippet = ""
                note = f"body:{token[:40]}"
                if snippet:
                    note += f" :: {str(snippet)[:120]}"
                try:
                    if self.traffic.bind(finding.node_id, digest, self.graph, role="supporting", note=note):
                        bound += 1
                except Exception:
                    continue
        return bound

    def _steps_for(self, intent: _host().ExplorationNode) -> list[str]:
        """Translate intent summary into real probe commands."""
        text = intent.text.lower()
        if text.startswith("custom tool "):
            return [intent.text]
        if text.startswith("auto "):
            from modules.auto_registry import steps_for as _auto_steps

            resolved = _auto_steps(intent.text, "")
            if resolved:
                return resolved
        target = self._target_for(intent)
        target = (target or "").strip()
        if not target:
            return [f"echo no-target: cannot probe without scope; register scope first: {intent.text[:120]}"]
        if "verify existing foothold" in text:
            return [f"atomic_shell {target} --verify".strip()]
        action_marker = "run action: "
        if intent.text.startswith(action_marker):
            command = intent.text[len(action_marker) :].strip()
            explicit = _host()._explicit_action_command(intent.text)
            if explicit:
                command = explicit
                if command.startswith("lazynmap ") and len(command.split()) >= 2:
                    host = command.split()[1]
                    return [command, f"auto_populate {host}".strip()]
                return [command]
            self.activity.emit(
                self.name,
                "sanitize",
                f"intent #{intent.node_id}: 'run action:' held prose or an unknown verb; routing to the agent/playbook",
                intent_id=intent.node_id,
            )
        host_flag = f" {target}"
        use_lazynmap = getattr(self, "shell", None) is not None
        fresh_scan = _host()._fresh_scan_path(target, _host()._scan_reuse_sec())
        if not _host()._host_like_target(target):
            ping_first: list[str] = []
        elif use_lazynmap:
            ping_first = [f"ping {target}".strip()]
        else:
            ping_first = [f"ping -c 1 -W 2 {target} 2>&1"]
        scan_first: list[str] = []
        if fresh_scan:
            scan_first = [f"auto_populate {target}".strip()]
            if use_lazynmap:
                self.activity.emit(
                    self.name,
                    "scan-reuse",
                    f"reusing fresh scan {fresh_scan}; skipping a second nmap against {target}",
                    intent_id=intent.node_id,
                )
        elif use_lazynmap:
            scan_first = [f"lazynmap {target}".strip()]
        else:
            scan_first = [f"nmap -sV --top-ports 100{host_flag}".strip()]
        if "baseline recon" in text or "enumerate" in text:
            return (
                ping_first + scan_first + ([] if use_lazynmap else [f"curl -sSI --max-time 15 http://{target}".strip()])
            )
        if "extend finding" in text:
            if use_lazynmap:
                return ping_first + scan_first
            steps = [f"curl -sS -m 20 http://{target}".strip()]
            if _host()._scan_aggressive():
                steps.append(f"nmap -sV -p- --min-rate 500{host_flag}".strip())
            return ping_first + steps
        if "re-drive" in text or "serial chain" in text:
            if use_lazynmap:
                return ping_first + scan_first
            return (
                ping_first
                + scan_first
                + [
                    f"curl -sS -m 20 -I http://{target}".strip(),
                ]
            )
        chain_step = re.search(r"chain ([a-z0-9_-]+) step ([a-z0-9_-]+)", intent.text)
        if chain_step is not None:
            return [f"chain {chain_step.group(1)} step {chain_step.group(2)}"]
        from modules.auto_registry import steps_for as _auto_keyword_steps

        keyword_resolved = _auto_keyword_steps(intent.text, target)
        if keyword_resolved:
            return keyword_resolved
        if _host()._technique_deterministic_enabled() and _host()._technique_intent(intent.text):
            technique_resolved = _host()._technique_steps(intent.text)
            if technique_resolved:
                return technique_resolved
        if _host()._initial_access_intent(text):
            cover = " --all" if _host()._auto_pwn_cover_all() else ""
            return [f"auto_pwn {target}{cover}".strip()]
        if use_lazynmap:
            return (
                ping_first
                + scan_first
                + [
                    f"curl -sS -m 20 -I http://{target}".strip(),
                    f"dig +short {target}".strip(),
                ]
            )
        return (
            ping_first
            + scan_first
            + [
                f"curl -sS -m 20 -I http://{target}".strip(),
                f"dig +short {target}".strip(),
            ]
        )

    def _credit_goal_from_evidence(
        self, intent: _host().ExplorationNode, command: str, output: str, evidence_id: int
    ) -> None:
        """Mark a pending goal done when the evidence directly satisfies it.

        The planner otherwise keeps re-queueing ``collect BloodHound ZIP``
        after the ZIP was collected, because only the LLM could call
        ``prove_goal`` and the local model rarely does. A bloodhound run
        that produced a ZIP (or fused graph output) proves a bloodhound
        goal deterministically, so the next round stops planning it.

        Args:
            intent: Intent that produced the evidence.
            command: Command line that ran.
            output: Captured output.
            evidence_id: Fact node id used as proof.
        """
        family = _host().action_family(command)
        if family != "bloodhound":
            return
        lowered = str(output or "").lower()
        if not ("bloodhound" in lowered or ".zip" in lowered or "compressing output" in lowered):
            return
        for goal in self.graph.list("goal"):
            if goal.state != "pending":
                continue
            if _host().action_family(goal.text) != "bloodhound":
                continue
            self.graph.add_edge(evidence_id, goal.node_id, "proves")
            self.graph.set_state(goal.node_id, "done")
            self.activity.emit(
                "planner",
                "goal",
                f"goal #{goal.node_id} proven by evidence #{evidence_id} (bloodhound collection)",
                intent_id=intent.node_id,
            )

    def _writeback(
        self, intent: _host().ExplorationNode, transcripts: list[tuple[str, str]], allow_finding: bool = True
    ) -> dict:
        """Write one aggregated fact plus assets/findings atomically with dedupe."""
        wrote = {"facts": 0, "assets": 0, "findings": 0}
        listing_noise = ListingNoiseDetector()
        useful = []
        for cmd, out in transcripts:
            raw = (out or "").strip()
            cleaned = _host().strip_loop_ui_noise(raw).strip() if raw else ""
            if not cleaned:
                continue
            if raw.startswith("execution failed:"):
                continue
            if listing_noise.observe(cmd, raw):
                continue
            useful.append((cmd, cleaned))
        if not useful:
            return wrote
        best_cmd, best_out = max(useful, key=lambda pair: len(pair[1]))
        evidence = f"{best_cmd} :: {best_out[:300]}"
        summary_bits = []
        for cmd, out in useful[:3]:
            first = next((ln.strip() for ln in out.splitlines() if ln.strip()), out[:120])
            summary_bits.append(f"{cmd[:60]} => {first[:120]}")
        fact_text = f"intent #{intent.node_id} [{intent.text[:100]}]: " + " | ".join(summary_bits)
        fact = self.graph.add_node(
            "fact",
            f"{fact_text[:600]}",
            state="done",
            meta={
                "worker": self.name,
                "evidence": evidence[:500],
                "confidence": "observed",
                "observation_scope": derive_scope(fact_text, transcripts),
            },
        )
        self.graph.add_edge(intent.node_id, fact.node_id, "yields")
        wrote["facts"] = 1
        try:
            self._credit_goal_from_evidence(intent, best_cmd, best_out, fact.node_id)
        except Exception:
            pass
        seen_assets: set[tuple[str, str]] = set()
        for _, out in useful:
            for host in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", out)[:8]:
                if ("ip", host) not in seen_assets:
                    seen_assets.add(("ip", host))
                    try:
                        asset = self.assets.insert("ip", host, task_id=self.graph.task_id)
                    except ValueError:
                        continue
                    self.graph.anchor(fact.node_id, asset.asset_id)
                    wrote["assets"] += 1
            for host in re.findall(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", out.lower())[:8]:
                if ("subdomain", host) not in seen_assets and not _host()._is_file_like_value(host):
                    seen_assets.add(("subdomain", host))
                    try:
                        asset = self.assets.insert("subdomain", host, task_id=self.graph.task_id)
                    except ValueError:
                        continue
                    self.graph.anchor(fact.node_id, asset.asset_id)
                    wrote["assets"] += 1
            for match in re.findall(r"(\d+)/tcp\s+open\s+(\S+)?", out)[:8]:
                port = match[0]
                service = match[1] if len(match) > 1 else ""
                key = ("service", f"{port}/{service}")
                if key not in seen_assets:
                    seen_assets.add(key)
                    try:
                        asset = self.assets.insert(
                            "service", f"tcp/{port} {service}".strip(), task_id=self.graph.task_id
                        )
                    except ValueError:
                        continue
                    self.graph.anchor(fact.node_id, asset.asset_id)
                    wrote["assets"] += 1
        lowered = " ".join(out for _, out in useful).lower()
        finding_marks = (
            "vulnerable",
            "ms17",
            "rce",
            "sqli",
            "lfi",
            "unauthorized",
            "login:",
            "password:",
            "shell obtained",
        )
        word_boundary_marks = frozenset({"vulnerable", "rce", "sqli", "lfi", "unauthorized"})
        failure_marks = _host()._FINDING_FAILURE_MARKS
        evidence_lines = [
            line
            for line in lowered.splitlines()
            if re.search(r"\buid=\d+\(", line)
            or any(
                re.search(rf"\b{re.escape(mark)}\b", line) if mark in word_boundary_marks else mark in line
                for mark in finding_marks
            )
        ]
        if allow_finding and evidence_lines and not any(mark in lowered for mark in failure_marks):
            poc = f"{best_cmd}\n{best_out[:800]}"
            vulnclass, cve = _host()._derive_finding_class(f"{best_cmd} {best_out}")
            if str(best_cmd or "").strip().startswith("lazymode:script#"):
                from modules.loop.finding_class import class_for_finding, evidence_supports_class

                declared = class_for_finding({"vulnclass": vulnclass}, best_out)
                if declared and not evidence_supports_class(declared, best_out):
                    self.activity.emit(
                        self.name,
                        "reporter",
                        f"finding suppressed: lazymode output carries no typed {declared} evidence",
                        intent_id=intent.node_id,
                    )
                    wrote["facts"] = max(1, int(wrote.get("facts", 0)))
                    return wrote
            label = cve or (vulnclass.upper() if vulnclass else "")
            name = f"{label} via {best_cmd[:60]}".strip() if label else f"possible issue via {best_cmd[:80]}"
            text = f"{name}: {best_out[:300]}"
            existing = self.graph.has_finding(text)
            if existing is not None:
                self.activity.emit(
                    self.name,
                    "dedupe",
                    f"finding #{existing.node_id} already covers: {text[:120]}",
                    intent_id=intent.node_id,
                )
                self.graph.add_edge(intent.node_id, existing.node_id, "proves")
                try:
                    _host().EvidenceStore(self.graph.task_id).add(existing.node_id, "poc", poc[:2000])
                except Exception:
                    pass
                return wrote
            finding = (
                _host()
                .FindingService(self.graph.task_id, self.graph, self.activity, self.store)
                .report(
                    name=name,
                    summary=best_out[:400],
                    poc=poc[:1500],
                    vulnclass=vulnclass,
                    intent_id=intent.node_id,
                    asset_ids=self.graph.anchors_for(intent.node_id),
                    auto_verify=True,
                )
            )
            self.graph.add_edge(intent.node_id, finding.node_id, "proves")
            for asset_id in self.graph.anchors_for(intent.node_id):
                self.graph.anchor(finding.node_id, asset_id)
            anchors = self.graph.anchors_for(fact.node_id)
            if anchors:
                self.graph.anchor(finding.node_id, anchors[0])
            try:
                _host().EvidenceStore(self.graph.task_id).add(finding.node_id, "poc", poc[:2000])
            except Exception:
                pass
            try:
                for record in self.traffic.read(3):
                    digest = str(record.get("digest", ""))
                    if digest and not listing_noise.observe(
                        str(record.get("command", "")), str(record.get("output", ""))
                    ):
                        self.traffic.bind(finding.node_id, digest, self.graph, role="supporting", note="auto-bound")
            except Exception:
                pass
            try:
                self._auto_bind_body_hits(finding, f"{best_cmd} {best_out[:400]}")
            except Exception:
                pass
            wrote["findings"] = 1
        return wrote
