"""Single execution engine for YAML orchestration chains.

``chain_registry`` resolves and validates; this module executes. It owns
step conditions, timeouts, retries, error policy, output capture (text,
regex and JSON), post-step verification, pre-step LLM-predicted
pre-checks, parallel step groups, branching, approval gates, checkpoints
and the structured result every caller (CLI, loop, MCP) consumes. It
never retries a successful step, never hides a failure unless the YAML
asked for it, and never writes to the graph directly: sink tags travel
in the result so the outcome bus can fan them out.
"""

from __future__ import annotations

import concurrent.futures as futures
import glob
import hashlib
import json
import logging
import os
import random
import re
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from modules.chain_registry import (
    STEP_TOKEN_RE,
    Chain,
    ChainStep,
    render_text,
    step_gate_verdict,
)
from modules.chain_state import new_run_id, write_checkpoint
from modules.detection_map import detection_for_command
from modules.lazy_deviations import DeviationLedger

_LOG = logging.getLogger("modules.chain_runner")
_SHELL_META = re.compile(r"[;&|<>`$]")
_MAX_CAPTURE_CHARS = 2000
_DEFAULT_TIMEOUT = 300.0
_MAX_RETRIES = 5
_MAX_TOTAL_TIMEOUT = 86_400.0
_MAX_STEP_JITTER_PCT = 100.0
_VERIFY_TIMEOUT = 120.0
_MAX_STEP_RUNS = 3
_MAX_REPLAN_INSERTS = 3
_MAX_EXPECT_EXITS = 8
_EXPECT_EXIT_MAX = 255
_MAX_PARALLEL_GROUP = 8
_MAX_FALLBACK_DEPTH = 1
_STREAMING_SINKS = ("chain_feed", "event_bus")

VERDICT_OBSERVED = "evidence_observed"
VERDICT_NOT_OBSERVED = "not_observed"
VERDICT_INSUFFICIENT = "insufficient_data"


class ChainStepBlocked(RuntimeError):
    """A chain step was refused by the worker guardrails (blocked/skipped)."""

    def __init__(self, status: str, detail: str) -> None:
        """Record the guard status and reason.

        Args:
            status: ``blocked`` or ``skipped``.
            detail: Guard reason string.
        """
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass
class StepOutcome:
    """One executed or skipped step.

    ``verdict`` carries the chain-of-evidence result for steps that
    declare hunting fields: ``evidence_observed`` (success with every
    required field present in the captured evidence), ``insufficient_data``
    (success but required fields missing) and ``not_observed`` (failure).
    """

    id: str = ""
    run: str = ""
    phase: str = ""
    status: str = "pending"
    output: str = ""
    reason: str = ""
    attempts: int = 0
    captured: str = ""
    verify_output: str = ""
    artifacts: list[str] = field(default_factory=list)
    sinks: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    verdict: str = ""
    evidence_refs: list[str] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    budget_used: dict[str, int] = field(default_factory=dict)
    from_fallback: bool = False
    capability_note: str = ""
    detection: str = ""

    @property
    def ok(self) -> bool:
        """Return True for success, dry-run and skipped steps."""
        return self.status in ("ok", "dry-run", "skipped")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view."""
        return {
            "id": self.id,
            "run": self.run,
            "phase": self.phase,
            "status": self.status,
            "output": self.output,
            "reason": self.reason,
            "attempts": self.attempts,
            "captured": bool(self.captured),
            "verify_output": self.verify_output,
            "artifacts": list(self.artifacts),
            "sinks": list(self.sinks),
            "duration_ms": round(self.duration_ms, 2),
            "verdict": self.verdict,
            "evidence_refs": list(self.evidence_refs),
            "missing_fields": list(self.missing_fields),
            "alternatives": list(self.alternatives),
            "budget_used": dict(self.budget_used),
            "capability_note": self.capability_note,
            "detection": self.detection,
        }


@dataclass
class ChainRunResult:
    """Structured result of one chain execution.

    ``ok`` and ``finalization`` are two distinct signals and must not be
    conflated: ``ok`` reports whether the chain ran to completion (every step
    succeeded, or a fallback rescued a failed primary), while
    ``finalization['verdict']`` is the evidence-gated outcome and is the only
    authoritative measure of success. A chain can finish ``ok`` yet remain
    ``partial`` when it captured no evidence, so success rates must be computed
    from the finalization verdict, never from ``ok`` alone.
    """

    name: str = ""
    target: str = ""
    ok: bool = True
    aborted: bool = False
    reason: str = ""
    run_id: str = ""
    steps: list[StepOutcome] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)
    artifacts: list[str] = field(default_factory=list)
    branches: list[str] = field(default_factory=list)
    filtered: int = 0
    started_at: float = 0.0
    finished_at: float = 0.0
    plan_warnings: list[str] = field(default_factory=list)
    fallback_used: str = ""
    fallback_depth: int = 0
    verdicts: dict[str, str] = field(default_factory=dict)
    finalization: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view."""
        return {
            "name": self.name,
            "target": self.target,
            "ok": self.ok,
            "aborted": self.aborted,
            "reason": self.reason,
            "run_id": self.run_id,
            "steps": [step.to_dict() for step in self.steps],
            "variables": dict(self.variables),
            "artifacts": list(self.artifacts),
            "branches": list(self.branches),
            "filtered": self.filtered,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "plan_warnings": list(self.plan_warnings),
            "fallback_used": self.fallback_used,
            "fallback_depth": self.fallback_depth,
            "verdicts": dict(self.verdicts),
            "finalization": dict(self.finalization),
            "duration_ms": round(max(0.0, self.finished_at - self.started_at) * 1000, 2),
        }

    @property
    def chain_proven(self) -> bool:
        """Return whether every declared hunting dependency is observed."""
        return bool(self.verdicts) and all(value == VERDICT_OBSERVED for value in self.verdicts.values())


@dataclass
class ReplanContext:
    """What one replanner may do after a step executes.

    The runner owns the context: a replanner records desired changes and
    the runner applies them under its own caps, so a misbehaving advice
    source cannot break the chain invariants.
    """

    chain_name: str = ""
    target: str = ""
    outcome: StepOutcome | None = None
    executed_ids: list[str] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)
    _vars: dict[str, str] = field(default_factory=dict)
    _inserts: list[ChainStep] = field(default_factory=list)
    _skip_rest: bool = False

    def set_var(self, name: str, value: str) -> None:
        """Record a variable the next steps should see."""
        if STEP_TOKEN_RE.fullmatch(f"{{{name}}}") is not None:
            self._vars[name] = str(value)[:_MAX_CAPTURE_CHARS]

    def insert_step(self, step: ChainStep) -> None:
        """Record one step to execute right after the finished step."""
        if isinstance(step, ChainStep) and str(step.run).strip():
            self._inserts.append(step)

    def skip_rest(self) -> None:
        """Record that remaining steps must not execute."""
        self._skip_rest = True

    @property
    def applied_vars(self) -> dict[str, str]:
        """Return recorded variable changes."""
        return dict(self._vars)

    @property
    def inserted(self) -> list[ChainStep]:
        """Return recorded steps to insert."""
        return list(self._inserts)

    @property
    def skip_rest_flag(self) -> bool:
        """Return True when remaining steps should be skipped."""
        return self._skip_rest


def _default_scope_authorizer():
    """Return the payload-backed scope authorizer when no callback is bound."""
    from core.command_scope import build_scope_authorizer

    return build_scope_authorizer()



class ChainRunner:
    """Execute one chain with per-step policy and structured outcomes."""

    def __init__(
        self,
        chain: Chain,
        tokens: dict[str, str] | None = None,
        shell: Any = None,
        executor: Callable[[str], str] | None = None,
        default_timeout: float = _DEFAULT_TIMEOUT,
        dry_run: bool = False,
        on_step: Callable[[StepOutcome], None] | None = None,
        retry_backoff: float = 0.5,
        total_timeout: float = 0.0,
        approver: Callable[[str, str], bool] | None = None,
        checkpoint_dir: str | os.PathLike | None = None,
        run_id: str = "",
        resume_state: dict[str, Any] | None = None,
        step_filter: set[str] | None = None,
        replanner: Callable[[ReplanContext], None] | None = None,
        command_filter: Callable[[str], str] | None = None,
        fallback_loader: Callable[[str], Chain | None] | None = None,
        max_fallback_depth: int = _MAX_FALLBACK_DEPTH,
        fallback_depth: int = 0,
        pace: bool = True,
        authorize: Callable[[str], str] | None = None,
        max_cumulative_step_sec: float = 0.0,
        max_cumulative_step_tokens: int = 0,
    ) -> None:
        """Bind the chain, the execution primitive and operator switches.

        Args:
            chain: Chain to execute.
            tokens: Chain tokens (target, playbook, artefact paths...).
            shell: Live cmd2 shell for verb steps (None uses raw exec).
            executor: Optional alternative execution primitive.
            default_timeout: Per-step wall clock fallback.
            dry_run: Resolve without executing anything.
            on_step: Optional per-step observer callback.
            retry_backoff: Base seconds between retry attempts.
            total_timeout: Whole-chain wall clock cap (0 disables).
            approver: Callback for ``confirm`` steps (None: denied).
            checkpoint_dir: When set, persist resumable checkpoints.
            run_id: Explicit run id (else generated with checkpointing).
            resume_state: Previously saved checkpoint to continue from.
            step_filter: Restrict execution to these step ids.
            replanner: Optional after-step advice hook.
            command_filter: Optional transform applied to every command
                (run and verify) right before execution, such as the
                retry-session ``sudo -A`` askpass rewrite. A filter
                error keeps the original command instead of aborting.
            fallback_loader: Resolver for the chain's ``fallback``
                name (default: ``chain_registry.get``).
            max_fallback_depth: How many fallback hops one run may take.
            fallback_depth: Current fallback depth (internal).
            pace: Enable defense-aware inter-step pacing. The shared
                EdrPacer stays inert until a step runs slowly or its
                output shows reset/timeout markers, then it inserts a
                bounded quiet period before the next step, matching the
                autonomous loop's OPSEC behaviour. Dry runs never pace.
            authorize: Optional callback ``(command) -> refusal`` consulted
                before every executed command (step, pre_check, verify).
                A non-empty refusal blocks the step instead of running it.
            max_cumulative_step_sec: Optional cumulative executed-step time
                cap in seconds (0 disables). Exceeding it skips remaining
                steps and aborts the run without falling back.
            max_cumulative_step_tokens: Optional cumulative estimated token
                cap across executed steps (0 disables).
        """
        self.chain = chain
        self._steps_by_id: dict[str, ChainStep] = {step.identifier: step for step in chain.steps if step.identifier}
        self.tokens = {str(key): str(value) for key, value in (tokens or {}).items()}
        self.shell = shell
        self.executor = executor
        self.default_timeout = max(1.0, float(default_timeout or _DEFAULT_TIMEOUT))
        self.dry_run = bool(dry_run)
        self.on_step = on_step
        self.retry_backoff = max(0.0, float(retry_backoff))
        self.total_timeout = min(_MAX_TOTAL_TIMEOUT, max(0.0, float(total_timeout or 0.0)))
        self.approver = approver
        self.checkpoint_dir = checkpoint_dir
        self.run_id = str(run_id or "")
        self.step_filter = {str(item) for item in (step_filter or set()) if str(item)}
        self.replanner = replanner
        self.command_filter = command_filter
        self.fallback_loader = fallback_loader
        self.max_fallback_depth = max(0, int(max_fallback_depth))
        self.fallback_depth = max(0, int(fallback_depth))
        self.resume_state = resume_state if isinstance(resume_state, dict) else None
        self._replan_inserts_total = 0
        self.pace = bool(pace)
        self.authorize = authorize
        self.max_cumulative_step_sec = max(0.0, float(max_cumulative_step_sec or 0.0))
        self.max_cumulative_step_tokens = max(0, int(max_cumulative_step_tokens or 0))
        self.cumulative_step_sec = 0.0
        self.cumulative_step_tokens = 0
        self._pacer: Any = None
        if self.pace and not self.dry_run:
            try:
                from modules.loop_guardrails import EdrPacer

                self._pacer = EdrPacer.from_config()
            except Exception:
                self._pacer = None

    def _record_step_cost(self, outcomes: list[StepOutcome]) -> str:
        """Accumulate executed-step time/tokens and report an exceeded cap.

        Args:
            outcomes: Step outcomes just executed this iteration.

        Returns:
            Empty string when within budget, else a block reason.
        """
        for outcome in outcomes:
            if outcome.status != "ok" and outcome.status != "failed" and outcome.status != "timeout":
                continue
            self.cumulative_step_sec += max(0.0, float(outcome.duration_ms or 0.0) / 1000.0)
            try:
                from modules.loop.tokens import estimate_tokens

                chars = len(outcome.run or "") + len(outcome.output or "") + len(outcome.verify_output or "")
                self.cumulative_step_tokens += estimate_tokens(chars)
            except Exception:
                self.cumulative_step_tokens += len(outcome.output or "") // 4
        if self.max_cumulative_step_sec > 0.0 and self.cumulative_step_sec > self.max_cumulative_step_sec:
            return (
                f"cumulative step time budget exceeded: "
                f"{self.cumulative_step_sec:.2f}s > {self.max_cumulative_step_sec:.2f}s"
            )
        if self.max_cumulative_step_tokens > 0 and self.cumulative_step_tokens > self.max_cumulative_step_tokens:
            return (
                f"cumulative step token budget exceeded: "
                f"{self.cumulative_step_tokens} > {self.max_cumulative_step_tokens}"
            )
        return ""

    def _pace_after(self, outcome: StepOutcome, started: float, step: ChainStep | None = None) -> None:
        """Feed one executed step to the pacer and sleep if required.

        Two delay sources combine (larger wins): the step's own
        ``sleep``/``jitter`` declaration and the shared EdrPacer, which
        scores slow steps and reset/timeout markers so a calm chain
        never sleeps. Any inserted delay is clamped to the remaining
        whole-chain budget so pacing never pushes a run past its
        timeout.

        Args:
            outcome: The step just delivered.
            started: Monotonic start time of the whole run.
            step: The executed step (per-step pacing overrides); None
                skips the per-step path (parallel groups).
        """
        if self.dry_run or outcome.status != "ok":
            return
        delay = 0.0
        if step is not None and (step.sleep > 0.0 or step.jitter > 0.0):
            delay = float(step.sleep)
            if step.jitter > 0.0 and delay > 0.0:
                spread = min(_MAX_STEP_JITTER_PCT, max(0.0, step.jitter)) / 100.0
                delay *= random.uniform(max(0.0, 1.0 - spread), 1.0 + spread)
        if self._pacer is not None:
            try:
                self._pacer.observe(outcome.run, outcome.duration_ms / 1000.0, outcome.captured or outcome.output)
                delay = max(delay, self._pacer.inter_step_delay())
                self._pacer.decay()
            except Exception:
                pass
        task_id = str(self.tokens.get("task_id", "") or "")
        if task_id:
            try:
                from modules.loop import risk_budget

                phase_text = step.phase if step is not None else ""
                pacing = risk_budget.phase_pacing(task_id, phase_text)
                delay = max(delay, float(pacing.get("wait_sec", 0.0) or 0.0))
            except Exception:
                pass
        if delay <= 0.0:
            return
        if self.total_timeout:
            remaining = self.total_timeout - (time.time() - started)
            delay = min(delay, max(0.0, remaining))
        if delay > 0.0:
            time.sleep(delay)

    def run(self) -> ChainRunResult:
        """Execute the chain in order and return every step outcome."""
        started = time.time()
        try:
            from modules.browser_sync import ensure_wiring

            ensure_wiring()
        except Exception:
            pass
        state = self.resume_state if isinstance(self.resume_state, dict) else {}
        state_variables = {str(key): str(value) for key, value in (state.get("variables") or {}).items()}
        variables = {**self.chain.defaults, **self.chain.vars, **state_variables, **self.tokens}
        captured_keys: set[str] = {str(key) for key in (state.get("captured_keys") or [])}
        verdicts: dict[str, str] = {str(key): str(value) for key, value in (state.get("verdicts") or {}).items()}
        self._idempotency_keys: set[str] = {
            str(key) for key in (state.get("idempotency_keys") or []) if str(key).strip()
        }
        resumed_ok = {
            str(entry.get("id"))
            for entry in (state.get("steps") or [])
            if isinstance(entry, dict) and entry.get("status") in ("ok", "dry-run", "skipped")
        }
        resumed_run_id = self.run_id or str(state.get("run_id", "") or "")
        for key in self._idempotency_keys:
            prefix = f"{resumed_run_id}:"
            if key.startswith(prefix):
                resumed_ok.add(key[len(prefix) :])
        steps = list(self.chain.steps)
        filtered = 0
        if self.step_filter:
            filtered = sum(1 for step in steps if step.identifier not in self.step_filter)
            steps = [step for step in steps if step.identifier in self.step_filter]
        if not self.run_id and self.checkpoint_dir:
            self.run_id = new_run_id(self.chain.name)
            result_run_id = self.run_id
        else:
            result_run_id = self.run_id
        result = ChainRunResult(
            name=self.chain.name,
            target=str(self.tokens.get("target", "") or ""),
            started_at=started,
            run_id=result_run_id,
            filtered=filtered,
        )
        self._save_checkpoint(result, variables, captured_keys, 0, "running", verdicts)
        step_index: dict[str, int] = {step.identifier: pos for pos, step in enumerate(steps)}
        executions: dict[str, int] = {}
        step_budget_exceeded = False
        index = 0
        while 0 <= index < len(steps):
            if self.total_timeout and (time.time() - started) > self.total_timeout:
                result.steps.extend(self._skip_remaining(steps, index, "total timeout"))
                result.ok = False
                result.aborted = True
                result.reason = f"total timeout exceeded ({self.total_timeout:.0f}s)"
                break
            step = steps[index]
            executions[step.identifier] = executions.get(step.identifier, 0) + 1
            if executions[step.identifier] > _MAX_STEP_RUNS and not self.dry_run:
                outcome = StepOutcome(
                    id=step.identifier,
                    run=render_text(step.run, variables),
                    phase=step.phase,
                    status="skipped",
                    reason="loop guard: step already ran three times",
                )
                result.steps.append(outcome)
                result.ok = False
                result.aborted = True
                result.reason = f"loop guard: {step.identifier} exceeded {_MAX_STEP_RUNS} runs"
                break
            if step.identifier in resumed_ok:
                outcome = StepOutcome(
                    id=step.identifier,
                    run=render_text(step.run, variables),
                    phase=step.phase,
                    status="skipped",
                    reason="resumed (already completed)",
                )
                result.steps.append(outcome)
                self._deliver(outcome)
                index += 1
                continue
            if step.parallel and not self.dry_run:
                group = [step]
                cursor = index + 1
                while cursor < len(steps) and steps[cursor].parallel and len(group) < _MAX_PARALLEL_GROUP:
                    group.append(steps[cursor])
                    cursor += 1
                self._warn_parallel_group(result, step, group, steps, cursor)
                outcomes, group_failure = self._run_parallel_group(
                    group, executions, resumed_ok, variables, captured_keys, dict(verdicts)
                )
                result.steps.extend(outcomes)
                for group_outcome in outcomes:
                    self._record_verdict(verdicts, group_outcome)
                    if group_outcome.status == "ok":
                        self._idempotency_keys.add(f"{self.run_id}:{group_outcome.id}")
                for group_outcome in outcomes:
                    for artifact in group_outcome.artifacts:
                        if artifact and artifact not in result.artifacts:
                            result.artifacts.append(artifact)
                    self._deliver(group_outcome)
                ok_group = [out for out in outcomes if out.status == "ok"]
                if ok_group:
                    self._pace_after(max(ok_group, key=lambda out: out.duration_ms), started)
                cost_reason = self._record_step_cost(outcomes)
                if cost_reason:
                    result.steps.extend(self._skip_remaining(steps, cursor, cost_reason))
                    result.ok = False
                    result.aborted = True
                    result.reason = cost_reason
                    step_budget_exceeded = True
                    break
                replan_skip = False
                for group_outcome in outcomes:
                    if self._apply_replanner(
                        result, cursor - 1, group_outcome, steps, step_index, variables, captured_keys
                    ):
                        replan_skip = True
                        break
                self._save_checkpoint(result, variables, captured_keys, cursor, "running", verdicts)
                if replan_skip:
                    break
                if group_failure:
                    result.ok = False
                    result.aborted = True
                    result.reason = group_failure
                    break
                index = cursor
                continue
            outcome = self._run_step(step, variables, captured_keys, verdicts)
            result.steps.append(outcome)
            self._record_verdict(verdicts, outcome)
            if outcome.status == "ok":
                self._idempotency_keys.add(f"{self.run_id}:{outcome.id}")
            for artifact in outcome.artifacts:
                if artifact and artifact not in result.artifacts:
                    result.artifacts.append(artifact)
            self._deliver(outcome)
            self._pace_after(outcome, started, step)
            cost_reason = self._record_step_cost([outcome])
            if cost_reason:
                result.steps.extend(self._skip_remaining(steps, index + 1, cost_reason))
                result.ok = False
                result.aborted = True
                result.reason = cost_reason
                step_budget_exceeded = True
                self._save_checkpoint(result, variables, captured_keys, index + 1, "aborted", verdicts)
                break
            replan_skip = self._apply_replanner(result, index, outcome, steps, step_index, variables, captured_keys)
            self._save_checkpoint(result, variables, captured_keys, index + 1, "running", verdicts)
            if replan_skip:
                break
            if not outcome.ok:
                if outcome.status == "denied":
                    if not step.continue_on_error:
                        result.ok = False
                        result.aborted = True
                        result.reason = f"{outcome.id}: {outcome.reason or 'denied'}"
                        break
                    index += 1
                elif outcome.status != "skipped" and step.on_fail:
                    target_index = step_index.get(step.on_fail, -1)
                    if target_index >= 0:
                        result.branches.append(f"{step.identifier} --fail--> {step.on_fail}")
                        index = target_index
                        continue
                    if not step.continue_on_error:
                        result.ok = False
                        result.aborted = True
                        result.reason = f"{outcome.id}: {outcome.reason or 'failed'}"
                        break
                    index += 1
                else:
                    if not step.continue_on_error:
                        result.ok = False
                        result.aborted = True
                        result.reason = f"{outcome.id}: {outcome.reason or 'failed'}"
                        break
                    index += 1
            elif outcome.status == "ok" and step.on_success:
                target_index = step_index.get(step.on_success, -1)
                if target_index >= 0:
                    result.branches.append(f"{step.identifier} --success--> {step.on_success}")
                    index = target_index
                    continue
                index += 1
            else:
                index += 1
        result.ok = all(step.ok for step in result.steps) and not result.aborted
        if (
            not result.ok
            and not self.dry_run
            and not step_budget_exceeded
            and self.chain.fallback
            and self.chain.fallback != self.chain.name
            and self.fallback_depth < self.max_fallback_depth
        ):
            pre_fallback_count = len(result.steps)
            self._run_fallback_chain(result, variables, captured_keys, started)
            fallback_outcomes = result.steps[pre_fallback_count:]
            if result.fallback_used and fallback_outcomes:
                if all(outcome.ok for outcome in fallback_outcomes):
                    result.ok = True
                    result.aborted = False
                    result.reason = ""
        if self.dry_run:
            try:
                from modules.verb_manifest import plan_check

                result.plan_warnings = plan_check(steps, dict(variables))
            except Exception:
                result.plan_warnings = []
        result.variables = dict(variables)
        result.verdicts = dict(verdicts)
        result.finished_at = time.time()
        result.finalization = self._finalize_verdict(result)
        self._publish_result(result)
        state_name = "aborted" if result.aborted else "finished"
        self._save_checkpoint(result, variables, captured_keys, index, state_name, verdicts)
        return result

    def _finalize_verdict(self, result: ChainRunResult) -> dict[str, Any]:
        """Gate the chain verdict through the shared evidence finalizer.

        A chain that reports ``ok`` while no step captured evidence, or
        while steps stayed open (skipped, failed, denied), is downgraded
        exactly like an autonomous task: ``achieved`` must rest on
        execution evidence, not on the runner's self-report. Dry runs are
        exempt: they never execute and carry no evidence to verify.

        Args:
            result: The finished chain result.

        Returns:
            The finalizer decision dict for ``ChainRunResult.finalization``.
        """
        if self.dry_run:
            return {}
        try:
            from modules import lazy_finalizer

            executed = [step for step in result.steps if step.status == "ok"]
            captured = [step for step in executed if step.captured]
            observed = [value for value in result.verdicts.values() if value == VERDICT_OBSERVED]
            rescued = bool(result.fallback_used) and all(step.ok for step in result.steps if step.from_fallback)
            open_steps = [step.id for step in result.steps if not step.ok and not (rescued and not step.from_fallback)]
            decision = lazy_finalizer.decide(
                status="done" if not result.aborted else "failed",
                candidate_verdict="achieved" if (result.ok and not result.aborted) else "partial",
                facts=len(captured),
                findings=len(captured),
                confirmed=len(observed),
                tested=len(executed),
                pending_plan_steps=open_steps,
            )
            return decision.to_dict()
        except Exception:
            return {}

    def _skip_remaining(self, steps: list[ChainStep], start: int, reason: str) -> list[StepOutcome]:
        """Build skipped outcomes for steps that will not execute."""
        skipped: list[StepOutcome] = []
        for step in steps[start:]:
            skipped.append(
                StepOutcome(
                    id=step.identifier,
                    run=render_text(step.run, {}),
                    phase=step.phase,
                    status="skipped",
                    reason=reason,
                )
            )
        return skipped

    def _warn_parallel_group(
        self,
        result: ChainRunResult,
        first: ChainStep,
        group: list[ChainStep],
        steps: list[ChainStep],
        cursor: int,
    ) -> None:
        """Surface the two silent surprises of a parallel group as plan warnings.

        A run of parallel steps longer than the concurrency cap is split into
        waves that do not run together, and a ``depends_on`` pointing at another
        member of the same group cannot be ordered within it. Both change what
        the author asked for, so each is recorded on ``result.plan_warnings``
        rather than happening silently.

        Args:
            result: The result accumulating warnings.
            first: The step that opened the group.
            group: The steps gathered into this concurrent wave.
            steps: The full step list.
            cursor: The index just past the gathered group.
        """
        if cursor < len(steps) and steps[cursor].parallel:
            result.plan_warnings.append(
                f"parallel group at '{first.identifier}' hit the concurrency cap of "
                f"{_MAX_PARALLEL_GROUP}; further parallel steps run in a later wave, not concurrently"
            )
        group_ids = {member.identifier for member in group}
        for member in group:
            for dependency in getattr(member, "depends_on", None) or []:
                if dependency in group_ids:
                    result.plan_warnings.append(
                        f"step '{member.identifier}' declares depends_on '{dependency}' in its own "
                        f"parallel group; intra-group ordering is not guaranteed"
                    )

    def _run_parallel_group(
        self,
        group: list[ChainStep],
        executions: dict[str, int],
        resumed_ok: set[str],
        variables: dict[str, str],
        captured_keys: set[str],
        prior_verdicts: dict[str, str] | None = None,
    ) -> tuple[list[StepOutcome], str]:
        """Execute consecutive ``parallel`` steps concurrently.

        Every step runs through the same ``_run_step`` policy path in its
        own worker thread; the runner waits for the whole group before
        the next sequential step. Outcomes come back in declaration
        order. Parallel steps never capture or branch (registry
        validation forbids it), so threads never race on shared state.

        Args:
            group: Consecutive parallel steps in declaration order.
            executions: Per-step execution counters (loop guard).
            resumed_ok: Step ids already completed in a resumed run.
            variables: Shared variable map (read-only for the group).
            captured_keys: Untrusted-capture key set (read-only).

        Returns:
            Tuple of (outcomes in declaration order, failure reason).
            The failure reason is empty unless a step failed without
            ``continue_on_error``.
        """
        outcomes: list[StepOutcome] = []
        runnable: list[ChainStep] = []
        for step in group:
            executions[step.identifier] = executions.get(step.identifier, 0) + 1
            if step.identifier in resumed_ok:
                outcomes.append(
                    StepOutcome(
                        id=step.identifier,
                        run=render_text(step.run, variables),
                        phase=step.phase,
                        status="skipped",
                        reason="resumed (already completed)",
                    )
                )
            else:
                runnable.append(step)
        exceeded = [step for step in runnable if executions[step.identifier] > _MAX_STEP_RUNS]
        if exceeded:
            for step in runnable:
                outcomes.append(
                    StepOutcome(
                        id=step.identifier,
                        run=render_text(step.run, variables),
                        phase=step.phase,
                        status="skipped",
                        reason="loop guard: step already ran three times",
                    )
                )
            return outcomes, f"loop guard: {exceeded[0].identifier} exceeded {_MAX_STEP_RUNS} runs"
        thread_outcomes: dict[str, StepOutcome] = {}
        if runnable:
            pool = futures.ThreadPoolExecutor(max_workers=min(len(runnable), _MAX_PARALLEL_GROUP))
            snapshot = dict(prior_verdicts or {})
            scheduled = [
                (step, pool.submit(self._run_step, step, dict(variables), set(captured_keys), snapshot))
                for step in runnable
            ]
            try:
                for step, future in scheduled:
                    try:
                        thread_outcomes[step.identifier] = future.result()
                    except Exception as exc:
                        thread_outcomes[step.identifier] = StepOutcome(
                            id=step.identifier,
                            run=render_text(step.run, variables),
                            phase=step.phase,
                            status="failed",
                            reason=str(exc)[:300],
                        )
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
        by_id = {step.identifier: step for step in group}
        for step in group:
            executed = thread_outcomes.get(step.identifier)
            if executed is not None:
                outcomes.append(executed)
        failure = ""
        for outcome in outcomes:
            step = by_id.get(outcome.id)
            if outcome.ok or step is None or step.continue_on_error:
                continue
            failure = f"{outcome.id}: {outcome.reason or 'failed'}"
            break
        return outcomes, failure

    def _run_fallback_chain(
        self,
        result: ChainRunResult,
        variables: dict[str, str],
        captured_keys: set[str],
        started: float,
    ) -> None:
        """Execute the chain's ``fallback`` chain after a failed run.

        The fallback runs with the same tokens and run id so
        checkpoints, sinks and downstream correlation stay in one
        bucket. Depth is capped by ``max_fallback_depth`` so a fallback
        loop cannot recurse forever; a total-timeout overrun skips the
        fallback entirely instead of exceeding the operator budget.
        """
        loader = self.fallback_loader
        if loader is None:
            try:
                from modules.chain_registry import get as _registry_get

                loader = _registry_get
            except Exception:
                return
        name = (self.chain.fallback or "").strip()
        if not name:
            return
        try:
            fallback_chain = loader(name)
        except Exception:
            fallback_chain = None
        if fallback_chain is None or fallback_chain.name == self.chain.name:
            return
        remaining = self.total_timeout - (time.time() - started) if self.total_timeout else 0.0
        if self.total_timeout and remaining <= 0.0:
            return
        sub = ChainRunner(
            fallback_chain,
            tokens=self.tokens,
            shell=self.shell,
            executor=self.executor,
            default_timeout=self.default_timeout,
            dry_run=False,
            on_step=self.on_step,
            retry_backoff=self.retry_backoff,
            total_timeout=max(0.0, remaining),
            approver=self.approver,
            checkpoint_dir=self.checkpoint_dir,
            run_id=self.run_id,
            replanner=self.replanner,
            command_filter=self.command_filter,
            fallback_loader=self.fallback_loader,
            max_fallback_depth=self.max_fallback_depth,
            fallback_depth=self.fallback_depth + 1,
            pace=self.pace,
            authorize=self.authorize or _default_scope_authorizer(),
        )
        try:
            sub_result = sub.run()
        except Exception:
            return
        result.fallback_used = fallback_chain.name
        result.fallback_depth = self.fallback_depth + 1
        result.branches.append(f"{self.chain.name} --fail--> {fallback_chain.name}")
        for outcome in sub_result.steps:
            outcome.from_fallback = True
        result.steps.extend(sub_result.steps)
        for artifact in sub_result.artifacts:
            if artifact and artifact not in result.artifacts:
                result.artifacts.append(artifact)
        result.branches.extend(sub_result.branches)
        result.variables.update(sub_result.variables)
        if not result.reason:
            result.reason = sub_result.reason

    def _deliver(self, outcome: StepOutcome) -> None:
        """Publish the step outcome live, then invoke the observer callback."""
        self._publish_step(outcome)
        self._notify(outcome)

    def _promoted_sinks(self, outcome: StepOutcome) -> list[str]:
        """Return the step's declared state sinks for live per-step fan-out.

        A step's ``sinks:`` declaration is the author's intent to route
        that step's outcome to the world model, kill chain, findings or
        any other non-streaming surface. Those surfaces gate on proven
        ``chain`` events, so they are reached only on real success, never
        on a skip, dry-run or failure. The streaming surfaces are excluded
        because they already receive the ``chain_step`` event.

        Args:
            outcome: The executed step outcome.

        Returns:
            Ordered, de-duplicated list of declared non-streaming sinks,
            empty when the step did not truly execute successfully.
        """
        if outcome.status != "ok":
            return []
        return [sink for sink in dict.fromkeys(outcome.sinks) if sink and sink not in _STREAMING_SINKS]

    def _publish_step(self, outcome: StepOutcome) -> None:
        """Stream one executed step to the outcome bus (fail-soft).

        Chain steps publish ``chain_step`` events so consumers observe a
        long-running chain step by step. The steer flag is set only for
        failures the chain cannot resolve itself: neither an ``on_fail``
        branch nor ``continue_on_error`` keeps the chain navigating, so
        the run aborts and steering consumers react. Those land as a
        pending hint through the chain-feed sink and the planner proposes
        an approach on the same wake.

        A successful step that declares state sinks (``world_model``,
        ``killchain``, ``findings``, ...) also publishes a proven
        ``chain`` event routed only to those declared sinks, so mid-chain
        discoveries reach the world model and kill chain live instead of
        waiting for the whole-chain summary. Publishing never affects
        execution.
        """
        if self.dry_run:
            return
        step = self._steps_by_id.get(outcome.id)
        steer = (
            bool(
                not outcome.ok
                and outcome.status not in ("skipped", "denied")
                and not (step.on_fail or step.continue_on_error)
            )
            if step is not None
            else False
        )
        try:
            from modules.detection_oracle import get_oracle
            from modules.outcome_bus import OutcomeEvent, record

            alternatives = list(step.benign_alternatives) if step is not None else []
            detection_prob = 0.0
            try:
                detection_prob = float(
                    get_oracle().probability("bash", outcome.run, "execution", benign_alternatives=alternatives)
                )
            except Exception:
                detection_prob = 0.0

            task_id = str(self.tokens.get("task_id", "") or "")
            target = str(self.tokens.get("target", "") or "")
            step_sinks = list(_STREAMING_SINKS)
            if not outcome.ok and outcome.status not in ("skipped", "dry-run"):
                step_sinks.append("loop_state")
            gym = self._gym_context(target)
            record(
                OutcomeEvent(
                    kind="chain_step",
                    task_id=task_id,
                    target=target,
                    title=f"chain {self.chain.name} step {outcome.id or 'step'} [{self.run_id}]"[:120],
                    description=(outcome.reason or "step executed")[:300],
                    severity="low" if outcome.ok else "medium",
                    success=bool(outcome.ok),
                    source=self.chain.name,
                    command=outcome.run[:500],
                    sinks=step_sinks,
                    metadata={
                        "run_id": self.run_id,
                        "chain": self.chain.name,
                        "step_id": outcome.id,
                        "phase": outcome.phase,
                        "status": outcome.status,
                        "verdict": outcome.verdict,
                        "missing_fields": list(outcome.missing_fields),
                        "duration_ms": outcome.duration_ms,
                        "steer": steer,
                        "detection_prob": round(detection_prob, 4),
                        "benign_alternatives": alternatives,
                        **gym,
                    },
                ),
                sinks=step_sinks,
            )
            promoted = self._promoted_sinks(outcome)
            if promoted:
                record(
                    OutcomeEvent(
                        kind="chain",
                        task_id=task_id,
                        target=target,
                        host=target,
                        title=f"chain {self.chain.name} step {outcome.id or 'step'}"[:120],
                        description=(outcome.reason or "step observed")[:300],
                        severity="medium",
                        success=True,
                        source=self.chain.name,
                        command=outcome.run[:500],
                        output=outcome.captured or "",
                        artifacts=list(outcome.artifacts),
                        sinks=promoted,
                        metadata={
                            "run_id": self.run_id,
                            "chain": self.chain.name,
                            "step_id": outcome.id,
                            "phase": outcome.phase,
                            "verdict": outcome.verdict,
                            "evidence_refs": list(outcome.evidence_refs),
                        },
                    ),
                    sinks=promoted,
                )
        except Exception:
            pass

    def _gym_context(self, target: str) -> dict[str, str]:
        """Resolve the active gym id and scenario that own this target.

        Tokens win when a caller already bound gym context; otherwise the
        active gym registry is consulted by target. Resolution is
        best-effort so chain publication never depends on gym state.
        """
        gym_id = str(self.tokens.get("gym_id", "") or "")
        scenario = str(self.tokens.get("scenario", "") or "")
        if gym_id and scenario:
            return {"gym_id": gym_id, "scenario": scenario}
        try:
            from modules import gym_registry

            run = gym_registry.active_run_for_target(str(target or ""))
            if isinstance(run, dict) and run:
                gym_id = gym_id or str(run.get("challenge_id", "") or run.get("gym_id", "") or "")
                scenario = scenario or str(run.get("scenario", "") or "")
        except Exception:
            pass
        return {key: value for key, value in (("gym_id", gym_id), ("scenario", scenario)) if value}

    def _publish_result(self, result: ChainRunResult) -> None:
        """Publish the finished chain outcome to SQLite state and the event bus.

        ``chain_finished`` carries every run (``success`` is true only
        when the chain completed and was not aborted). ``chain_failed``
        adds the failure evidence the campaign event catalog matches:
        failed steps, failure classes, fallback status and gym context.
        Publication never raises into the run.
        """
        if self.dry_run:
            return
        try:
            from modules.failure_verdict import classify_failure, classify_outcome
            from modules.outcome_bus import OutcomeEvent, record

            failed = [step for step in result.steps if not step.ok and step.status != "skipped"]
            failed_rows: list[dict[str, Any]] = []
            classes: list[str] = []
            eligible_failed = False
            for step in failed[:8]:
                try:
                    verdict = classify_outcome(step)
                    failure_class = verdict.failure_class.value
                    if failure_class == "unknown" and step.status in ("blocked", "denied"):
                        classified = classify_failure(
                            step.run,
                            output=step.reason or step.output,
                            timed_out=False,
                        )
                        failure_class = classified.failure_class.value
                    if verdict.is_fallback_eligible:
                        eligible_failed = True
                except Exception:
                    failure_class = "unknown"
                if failure_class not in classes:
                    classes.append(failure_class)
                failed_rows.append(
                    {
                        "id": step.id,
                        "status": step.status,
                        "reason": (step.reason or "")[:200],
                        "failure_class": failure_class,
                        "command": (step.run or "")[:300],
                        "phase": step.phase,
                        "from_fallback": bool(step.from_fallback),
                    }
                )
            fallback_steps = [step for step in result.steps if step.from_fallback]
            rescued = bool(result.fallback_used) and bool(fallback_steps) and all(step.ok for step in fallback_steps)
            fallback_configured = bool(self.chain.fallback) and self.chain.fallback != self.chain.name
            success = bool(result.ok) and not result.aborted
            adaptive_steps = [
                step for step in result.steps if step.phase == "replan" and str(step.id).startswith("lazyalt_")
            ]
            adaptive_armed = str(self.tokens.get("adaptive", "") or "").strip().lower() in ("1", "true", "yes", "on")
            adaptive_failed = any(not step.ok and step.status != "skipped" for step in adaptive_steps)
            adaptive_rescued = bool(adaptive_steps) and not adaptive_failed and success
            fallback_failed = bool(fallback_configured and not rescued) or bool(
                adaptive_armed and eligible_failed and not adaptive_rescued
            )
            proven = str((result.finalization or {}).get("verdict", "") or "") == "achieved"
            target = str(self.tokens.get("target", "") or "")
            task_id = str(self.tokens.get("task_id", "") or "")
            gym = self._gym_context(target)
            metadata: dict[str, Any] = {
                "run_id": self.run_id,
                "chain": self.chain.name,
                "ok": bool(result.ok),
                "aborted": bool(result.aborted),
                "fallback_used": str(result.fallback_used or ""),
                "fallback_configured": fallback_configured,
                "fallback_failed": fallback_failed,
                "fallback_depth": int(result.fallback_depth or 0),
                "adaptive_armed": adaptive_armed,
                "adaptive_steps": [step.id for step in adaptive_steps][:8],
                "adaptive_failed": adaptive_failed,
                "proven": proven,
                "finalization_verdict": str((result.finalization or {}).get("verdict", "") or ""),
                "failed_steps": failed_rows,
                "failure_classes": classes,
                "tried_steps": [step.id for step in result.steps if step.id][:30],
                "phases": list(dict.fromkeys(step.phase for step in result.steps if step.phase))[:12],
                "artifacts": list(result.artifacts)[:12],
                **gym,
            }
            sinks = ["loop_state", "event_bus"]
            severity = "low" if success else "high"
            title = f"chain {self.chain.name} {'finished' if success else 'failed'} [{self.run_id}]"[:120]
            description = (result.reason or ("chain finished" if success else "chain failed"))[:300]
            record(
                OutcomeEvent(
                    kind="chain_finished" if success else "chain_failed",
                    task_id=task_id,
                    target=target,
                    host=target,
                    title=title,
                    description=description,
                    severity=severity,
                    success=success,
                    source=self.chain.name,
                    artifacts=list(result.artifacts)[:12],
                    sinks=sinks,
                    metadata=metadata,
                ),
                sinks=sinks,
            )
        except Exception:
            pass

    def _notify(self, outcome: StepOutcome) -> None:
        """Invoke the on_step callback, swallowing its errors."""
        if self.on_step is None:
            return
        try:
            self.on_step(outcome)
        except Exception:
            pass

    def _apply_replanner(
        self,
        result: ChainRunResult,
        index: int,
        outcome: StepOutcome,
        steps: list[ChainStep],
        step_index: dict[str, int],
        variables: dict[str, str],
        captured_keys: set[str],
    ) -> bool:
        """Consult the replanner after an executed step; returns skip flag."""
        if self.replanner is None or outcome.status in ("skipped", "denied"):
            return False
        context = ReplanContext(
            chain_name=self.chain.name,
            target=result.target,
            outcome=outcome,
            executed_ids=[entry.id for entry in result.steps],
            variables=dict(variables),
        )
        try:
            self.replanner(context)
        except Exception:
            return False
        self._record_replan_deviations(context)
        if context.skip_rest_flag:
            result.steps.extend(self._skip_remaining(steps, index + 1, "skip_rest (replanner)"))
            index_end = len(steps)
            self._save_checkpoint(
                result,
                variables,
                captured_keys,
                index_end,
                "finished",
            )
            return True
        for position, inserted in enumerate(context.inserted):
            if self._replan_inserts_total >= _MAX_REPLAN_INSERTS:
                break
            if inserted.identifier in step_index:
                continue
            self._replan_inserts_total += 1
            steps.insert(index + 1 + position, inserted)
            for join, later_step in enumerate(steps):
                step_index[later_step.identifier] = join
        for name, value in context.applied_vars.items():
            variables[name] = value
            captured_keys.add(name)
        return False

    def _record_replan_deviations(self, context: ReplanContext) -> None:
        """Surface what the replanner changed into the shared ledger.

        Sapper-v2 records planned-versus-actual deviations beside every
        result so successors honor how the plan moved. Here the same
        notes capture replanner effects: inserted steps, rebound
        variables and skip-rest decisions land in
        ``sessions/lazy/deviations.jsonl``. Never raises.

        Args:
            context: Replanner outcome with the requested changes.
        """
        try:
            ledger = DeviationLedger()
            scope = f"chain:{self.chain.name}:{self.run_id or context.chain_name}"
            for inserted in context.inserted:
                ledger.record(
                    scope,
                    planned="continue to next planned step",
                    actual=f"inserted step {inserted.identifier}",
                    reason="replanner inserted a step",
                    source="chain:replanner",
                )
            for name, value in context.applied_vars.items():
                ledger.record(
                    scope,
                    planned=f"{{{name}}} from chain defaults",
                    actual=f"{name}={value}",
                    reason="replanner rebound a variable",
                    source="chain:replanner",
                )
            if context.skip_rest_flag:
                ledger.record(
                    scope,
                    planned="continue remaining steps",
                    actual="skip remaining steps",
                    reason="replanner requested skip_rest",
                    source="chain:replanner",
                )
        except Exception:
            pass

    def _save_checkpoint(
        self,
        result: ChainRunResult,
        variables: dict[str, str],
        captured_keys: set[str],
        next_index: int,
        state_name: str,
        verdicts: dict[str, str] | None = None,
    ) -> None:
        """Persist a resumable snapshot when checkpointing is enabled."""
        if not self.checkpoint_dir or self.dry_run or not self.run_id:
            return
        try:
            write_checkpoint(
                self.checkpoint_dir,
                {
                    "run_id": self.run_id,
                    "chain": self.chain.name,
                    "target": result.target,
                    "state": state_name,
                    "variables": {**result.variables, **variables} if state_name != "running" else dict(variables),
                    "captured_keys": sorted(captured_keys),
                    "verdicts": dict(verdicts or {}),
                    "steps": [
                        {"id": entry.id, "status": entry.status, "reason": entry.reason} for entry in result.steps
                    ],
                    "next_index": int(next_index),
                    "idempotency_keys": sorted(
                        key for key in getattr(self, "_idempotency_keys", set()) if key.startswith(f"{self.run_id}:")
                    )[-500:],
                    "started_at": result.started_at,
                    "ok": bool(result.ok),
                    "aborted": bool(result.aborted),
                    "reason": result.reason,
                    "branches": result.branches,
                },
            )
        except Exception:
            pass

    @staticmethod
    def _record_verdict(verdicts: dict[str, str], outcome: StepOutcome) -> None:
        """Track one executed step's evidence verdict for dependency gates."""
        if outcome.verdict:
            verdicts[outcome.id] = outcome.verdict
        else:
            verdicts.pop(outcome.id, None)

    def _authorize(self, command: str) -> str:
        """Return the authorization refusal for one command, or empty.

        Args:
            command: Rendered command about to execute.

        Returns:
            Short refusal text when the bound callback rejects it; an
            unavailable callback fails closed with its error text.
        """
        if self.authorize is None:
            return ""
        try:
            return str(self.authorize(command) or "")[:300]
        except Exception as exc:
            return f"authorization unavailable: {exc}"[:300]

    def _run_step(
        self,
        step: ChainStep,
        variables: dict[str, str],
        captured_keys: set[str],
        prior_verdicts: dict[str, str] | None = None,
    ) -> StepOutcome:
        """Resolve and run one step according to its policy."""
        outcome = StepOutcome(
            id=step.identifier,
            run="",
            phase=step.phase,
            artifacts=list(step.artifacts),
            sinks=list(step.sinks),
            alternatives=list(step.benign_alternatives),
        )
        blocked = self._dependency_block(step, prior_verdicts)
        skip_reason, rendered = step_gate_verdict(
            step,
            lambda template, vars_: self._render_command(template, vars_, captured_keys),
            variables,
            blocked,
        )
        if skip_reason:
            outcome.status = "skipped"
            outcome.reason = skip_reason
            outcome.run = rendered
            return outcome
        outcome.run = rendered
        outcome.detection = detection_for_command(rendered)
        downgraded, capability_note = self._downgrade_privileged(rendered)
        if capability_note:
            rendered = downgraded
            outcome.run = rendered
            outcome.capability_note = capability_note
        if self.dry_run:
            outcome.status = "dry-run"
            return outcome
        refusal = self._authorize(rendered)
        if refusal:
            outcome.status = "blocked"
            outcome.reason = refusal
            return outcome
        refusal = self._security_gate(step, rendered)
        if refusal:
            outcome.status = "blocked"
            outcome.reason = refusal
            return outcome
        if step.pre_check:
            pre_command = self._render_command(step.pre_check, variables, captured_keys)
            refusal = self._authorize(pre_command)
            if refusal:
                outcome.status = "blocked"
                outcome.reason = f"pre_check: {refusal}"
                return outcome
            pre_ok, pre_out, pre_reason = self._execute(pre_command, self._pre_check_timeout(step))
            if not pre_ok:
                outcome.status = "skipped"
                outcome.reason = f"pre_check failed: {pre_reason or 'no output'}"
                outcome.verify_output = pre_out[:_MAX_CAPTURE_CHARS]
                return outcome
        approval_needed = bool(step.confirm)
        if self._consequence_gate(step, rendered):
            approval_needed = True
        if approval_needed:
            if self.approver is None:
                outcome.status = "denied"
                outcome.reason = "confirm step and no approver bound"
                return outcome
            if not self._ask_approval(step.identifier, rendered):
                outcome.status = "denied"
                outcome.reason = "approval denied"
                return outcome
        started = time.time()
        attempts = 0
        attempts_allowed = max(0, min(_MAX_RETRIES, int(step.retries or 0))) + 1
        budget_attempts = int((step.budget or {}).get("attempts") or 0)
        if budget_attempts:
            attempts_allowed = min(attempts_allowed, budget_attempts)
        timeout_used = step.timeout
        budget_seconds = int((step.budget or {}).get("seconds") or 0)
        if budget_seconds and (not timeout_used or timeout_used > budget_seconds):
            timeout_used = budget_seconds
        if attempts_allowed < 1:
            outcome.status = "skipped"
            outcome.reason = "budget: zero attempts configured"
            outcome.budget_used = {"attempts": 0}
            return outcome
        while attempts < attempts_allowed:
            attempts += 1
            ok, output, reason = self._execute(rendered, timeout_used, tuple(step.expect_exit))
            outcome.attempts = attempts
            outcome.output = output
            outcome.reason = reason
            if ok and step.expect and step.expect not in output:
                ok = False
                outcome.reason = f"expected text missing: {step.expect[:80]}"
            if ok and step.verify:
                verify_command = self._render_command(step.verify, variables, captured_keys)
                refusal = self._authorize(verify_command)
                if not refusal:
                    refusal = self._security_gate(step, verify_command)
                if refusal:
                    ok = False
                    outcome.reason = f"verify blocked: {refusal}"
                else:
                    verify_ok, verify_out, verify_reason = self._execute(verify_command, self._verify_timeout(step))
                    outcome.verify_output = verify_out
                    if not verify_ok:
                        ok = False
                        outcome.reason = f"verify failed: {verify_reason or 'no output'}"
            if ok:
                evidence_ok, evidence_reason, refs, missing = self._verify_evidence(step, outcome, variables)
                outcome.evidence_refs = refs
                outcome.missing_fields = missing
                outcome.budget_used = {"attempts": attempts}
                outcome.duration_ms = (time.time() - started) * 1000
                if not evidence_ok:
                    outcome.status = "failed"
                    outcome.reason = evidence_reason
                    outcome.verdict = VERDICT_NOT_OBSERVED
                    return outcome
                outcome.status = "ok"
                self._store_capture(step, output, outcome, variables, captured_keys)
                outcome.artifacts = [
                    render_text(path, variables) for path in step.artifacts if render_text(path, variables)
                ]
                if step.required_fields and missing:
                    outcome.verdict = VERDICT_INSUFFICIENT
                elif step.required_fields or step.evidence:
                    outcome.verdict = VERDICT_OBSERVED
                else:
                    outcome.verdict = ""
                return outcome
            if attempts < attempts_allowed and self.retry_backoff:
                time.sleep(min(self.retry_backoff * attempts, 3.0))
        outcome.status = "timeout" if outcome.reason == "timeout" else "failed"
        outcome.duration_ms = (time.time() - started) * 1000
        outcome.budget_used = {"attempts": attempts}
        if step.required_fields or step.evidence or step.depends_on:
            outcome.verdict = VERDICT_NOT_OBSERVED
        return outcome

    @staticmethod
    def _dependency_block(step: ChainStep, prior_verdicts: dict[str, str] | None) -> str:
        """Return a block reason when a declared dependency lacks evidence.

        Args:
            step: The step about to run.
            prior_verdicts: Verdicts of the steps executed so far in this
                run (id to verdict).

        Returns:
            Empty string when every dependency holds ``evidence_observed``
            evidence; otherwise the skip reason.
        """
        if not step.depends_on:
            return ""
        verdicts = prior_verdicts or {}
        for dependency in step.depends_on:
            state = verdicts.get(dependency, "")
            if state != VERDICT_OBSERVED:
                shown = state or "not executed"
                return f"dependency {dependency}: {shown}; attack chain unproven"
        return ""

    def _verify_evidence(
        self,
        step: ChainStep,
        outcome: StepOutcome,
        variables: dict[str, str],
    ) -> tuple[bool, str, list[str], list[str]]:
        """Verify artefact integrity and required-field presence.

        Args:
            step: The executed step.
            outcome: The outcome being filled.
            variables: Current chain variables (token rendering).

        Returns:
            Tuple of (ok, failure reason, evidence refs, missing fields).
        """
        from modules.hunt_verify import field_present

        events: list[dict[str, Any]] = []
        refs: list[str] = []
        rendered_keys = {render_text(key, variables): value for key, value in (step.evidence_sha256 or {}).items()}
        for template in step.evidence:
            path = render_text(template, variables)
            if any(marker in path for marker in "*?["):
                matches = sorted(glob.glob(path), key=os.path.getmtime)
                if not matches:
                    return False, f"evidence missing: {path}", refs, []
                path = os.path.abspath(matches[-1])
            if not path or not os.path.isfile(path):
                return False, f"evidence missing: {path}", refs, []
            refs.append(path)
            expected = rendered_keys.get(path) or step.evidence_sha256.get(template, "")
            if expected:
                digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
                if digest != expected.lower():
                    return False, f"evidence hash mismatch: {path}", refs, []
            events.extend(_load_json_events(path))
        if not step.evidence and step.required_fields:
            events.extend(_all_json_objects(outcome.output))
        missing: list[str] = []
        for field_name in step.required_fields:
            if not any(field_present(event, field_name) for event in events):
                missing.append(field_name)
        return True, "", refs, sorted(missing)

    def _consequence_gate(self, step: ChainStep, rendered: str) -> bool:
        """Return True when the step's consequence class requires approval."""
        try:
            from modules import consequence

            declared = str(getattr(step, "consequence_class", "") or "").strip()
            if declared:
                return consequence.requires_human_approval(rendered, declared)
            if consequence.auto_classify_enabled():
                return consequence.requires_human_approval(rendered)
        except Exception:
            return False
        return False

    def _ask_approval(self, step_id: str, command: str) -> bool:
        """Ask the bound approver, failure-closed."""
        if self.approver is None:
            return False
        try:
            return bool(self.approver(step_id, command))
        except Exception:
            return False

    def _security_gate(self, step: ChainStep, command: str) -> str:
        """Run the unified runtime guard before a chain step executes.

        Args:
            step: Step being checked (``confirm`` defers its own approval).
            command: Rendered command about to run.

        Returns:
            Empty string to proceed, else the refusal/block reason.
        """
        try:
            from modules import orchestrator_config

            cfg = orchestrator_config.loop_intel_config("runtime_guard") or {}
            if not bool(cfg.get("enabled", True)) or not bool(cfg.get("chain_enabled", True)):
                return ""
        except Exception:
            pass
        task_id = str(self.tokens.get("task_id", "") or "")
        try:
            from modules.lazy_loop import Guard

            decision = Guard(task_id).check("ChainStep", command, source="chain")
        except Exception as exc:
            return f"chain runtime guard unavailable: {str(exc)[:160]}"
        action = str(decision.get("action", "allow") or "allow")
        if action == "allow":
            return ""
        reason = str(decision.get("reason", "") or action)
        if action == "ask":
            if step.confirm:
                return ""
            if self._ask_approval(step.identifier, command):
                return ""
            action, reason = "denied", f"ask not approved: {reason}"
        self._notify_guard_block(task_id, step.identifier, action, reason, command)
        return f"security guard {action}: {reason}"

    @staticmethod
    def _notify_guard_block(task_id: str, step_id: str, action: str, reason: str, command: str) -> None:
        """Emit one risk_block notification for a chain step refused by the guard."""
        try:
            from modules import notification_hub

            notification_hub.dispatch_event(
                "risk_block",
                f"chain step {step_id} {action}",
                f"command={str(command)[:240]} reason={str(reason)[:200]}",
                severity="critical" if action in ("deny", "blocked", "denied") else "high",
                task_id=str(task_id or ""),
            )
        except Exception:
            pass

    def _downgrade_privileged(self, command: str) -> tuple[str, str]:
        """Rewrite a root/tty-only step to its unprivileged fallback in unattended runs.

        Chain steps historically invoked the privileged primitive directly
        (``lazynmap`` and peers) and aborted with a sudo refusal, cascading
        missing-artifact errors into every downstream step. The same
        capability table the loop worker uses applies here at the step
        executor, so a chain scan degrades to ``nmap -sT`` and actually
        produces the scan artefacts its successors consume.

        Args:
            command: Rendered step command.

        Returns:
            ``(command, note)``: unchanged command and empty note when no
            downgrade applies, else the fallback command and a reason.
        """
        try:
            from modules.verb_capabilities import downgrade_for_unattended, requires_privilege
            from utils import sudo_available

            if not requires_privilege(command):
                return command, ""
            if sudo_available():
                return command, ""
            target = str(self.tokens.get("target", "") or "")
            return downgrade_for_unattended(command, target)
        except Exception:
            return command, ""

    def _verify_timeout(self, step: ChainStep) -> float:
        """Return the wall clock budget for one verification command."""
        if step.timeout:
            return float(step.timeout)
        return min(self.default_timeout, _VERIFY_TIMEOUT)

    def _pre_check_timeout(self, step: ChainStep) -> float:
        """Return the wall clock budget for one pre-check command."""
        return self._verify_timeout(step)

    def _store_capture(
        self,
        step: ChainStep,
        output: str,
        outcome: StepOutcome,
        variables: dict[str, str],
        captured_keys: set[str],
    ) -> None:
        """Fill ``captured`` and derived variables from raw output.

        Capture order: regex (named groups become variables, the first
        value also lands in ``capture``), then JSON keys. Everything a
        capture produces becomes an untrusted key, so later raw shell
        steps re-render it quoted.
        """
        captured = ""
        if step.capture_regex:
            try:
                match = re.search(step.capture_regex, output)
            except re.error:
                match = None
            if match is not None:
                extracted = match.group(1) if match.groups else match.group(0)
                captured = str(extracted or "")[:_MAX_CAPTURE_CHARS]
                for name, value in (match.groupdict() or {}).items():
                    if value is not None and name:
                        variables[str(name)] = str(value)[:_MAX_CAPTURE_CHARS]
                        captured_keys.add(str(name))
        if step.capture_json:
            parsed = self._first_json(output)
            if isinstance(parsed, dict):
                keys = [key.strip() for key in step.capture_json.split(",") if key.strip()]
                for key in keys:
                    if key in parsed and parsed[key] is not None:
                        variables[key] = str(parsed[key])[:_MAX_CAPTURE_CHARS]
                        captured_keys.add(key)
                if not captured:
                    try:
                        captured = json.dumps(parsed)[:_MAX_CAPTURE_CHARS]
                    except (TypeError, ValueError):
                        captured = ""
        if step.capture:
            if captured:
                variables[step.capture] = captured
                captured_keys.add(step.capture)
            elif output.strip():
                captured = output.strip()[:_MAX_CAPTURE_CHARS]
                variables[step.capture] = captured
                captured_keys.add(step.capture)
        outcome.captured = captured

    @staticmethod
    def _first_json(output: str) -> Any:
        """Return the first JSON object embedded in the output, or None."""
        text = str(output or "")
        decoder = json.JSONDecoder()
        for position, char in enumerate(text):
            if char != "{":
                continue
            try:
                value, _ = decoder.raw_decode(text[position:])
            except ValueError:
                continue
            return value
        return None

    def _render_command(self, template: str, variables: dict[str, str], captured_keys: set[str]) -> str:
        """Render a command, shell-quoting every untrusted variable value.

        Captured output is untrusted (banners, HTTP bodies, tool output) and
        command-line var values reach the runner from outside the chain file.
        Both groups are single-quoted on substitution regardless of whether the
        step is a cmd2 verb or a raw-shell line, because the execution route is
        decided from the template, not the rendered text: a value carrying shell
        metacharacters must never be able to flip a verb step onto the raw shell
        and arrive unquoted. Only a variable the chain author explicitly lists in
        ``raw_vars`` keeps its verbatim form, and a captured key is never exempt
        even then, since its value originates with the target, not the operator.

        Args:
            template: The command template with ``{name}`` placeholders.
            variables: The substitution values.
            captured_keys: Keys whose values came from untrusted tool output.

        Returns:
            The rendered command with untrusted values shell-quoted.
        """
        text = str(template or "")
        raw_names = set(self.chain.raw_vars)
        for key, value in variables.items():
            if key in raw_names and key not in captured_keys:
                replacement = str(value)
            else:
                replacement = shlex.quote(str(value))
            text = text.replace("{" + key + "}", replacement)
        return text

    def _execute(
        self,
        command: str,
        timeout: int,
        expect_exits: tuple[int, ...] = (),
    ) -> tuple[bool, str, str]:
        """Run one command, record execution provenance, return (ok, output, reason)."""
        ok, output, reason = self._dispatch_execute(command, timeout, expect_exits)
        try:
            from modules import execution_integrity

            tokens = getattr(self, "tokens", {}) or {}
            execution_integrity.record_execution(
                command,
                tool="chain_step",
                source="chain",
                ok=bool(ok),
                output=str(output or ""),
                task_id=str(tokens.get("task_id", "") or ""),
                target=str(tokens.get("target", "") or ""),
            )
        except Exception:
            pass
        return ok, output, reason

    def _dispatch_execute(
        self,
        command: str,
        timeout: int,
        expect_exits: tuple[int, ...] = (),
    ) -> tuple[bool, str, str]:
        """Run one command with an optional timeout and return (ok, output, reason).

        The bound ``command_filter`` (retry sessions) rewrites the line first; a
        filter failure keeps the original command. A rendered line carrying a
        shell metacharacter is never treated as a verb, so an injected
        metacharacter in a captured value can only route the step onto the raw
        shell, where every untrusted value is already single-quoted by
        :meth:`_render_command` and so cannot escape; a cmd2-only verb simply
        fails closed there rather than executing the payload.
        """
        if self.command_filter is not None:
            try:
                command = str(self.command_filter(command))
            except Exception as exc:
                _LOG.debug("command_filter failed, using original command: %s", exc)
        limit = float(timeout or self.default_timeout)
        allowed = {
            code for code in expect_exits[:_MAX_EXPECT_EXITS] if isinstance(code, int) and 0 <= code <= _EXPECT_EXIT_MAX
        }
        if self.executor is not None:
            return self._call(lambda: self.executor(command), limit)
        if self.shell is None:
            return False, "", "no executor or shell"
        if self._is_verb(command):
            return self._run_verb_bounded(command, limit)
        return self._call(lambda: self._run_raw(command, limit, allowed), limit)

    def _verb_timeout_on_main(self, limit: float) -> bool:
        """Return True when a hung verb can be aborted in place via ``SIGALRM``.

        A positive timeout is only enforceable on the calling thread when that
        thread is the main thread and ``SIGALRM`` exists; those are the two
        preconditions :meth:`_run_shell_verb` needs to arm its watchdog.

        Args:
            limit: Wall-clock budget in seconds.

        Returns:
            True when the in-place SIGALRM watchdog is usable.
        """
        return limit > 0 and threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGALRM")

    def _run_verb_bounded(self, command: str, limit: float) -> tuple[bool, str, str]:
        """Run a cmd2 verb with a timeout honoured on and off the main thread.

        On the main thread the ``SIGALRM`` watchdog in :meth:`_run_shell_verb`
        aborts a hung verb in place. Off the main thread ``SIGALRM`` is
        unavailable, so the verb runs under a single-worker future whose
        timeout releases the chain instead of stalling it forever (the same
        guarantee the raw-shell path already provides via :meth:`_call`). That
        future cannot force-kill a running cmd2 verb, so the timeout frees the
        chain while the verb's thread may run on; :meth:`_call` logs that case
        rather than hiding it. A long network-bound step should therefore be a
        raw-shell step, whose process tree :func:`core.safe_exec.safe_run_shell`
        does kill on timeout. A zero budget disables both watchdogs.

        Args:
            command: The rendered verb line to execute.
            limit: Wall-clock budget in seconds (0 disables the timeout).

        Returns:
            The ``(ok, output, reason)`` triple expected by :meth:`_execute`.
        """
        if limit <= 0 or self._verb_timeout_on_main(limit):
            try:
                return True, self._run_shell_verb(command, limit), ""
            except TimeoutError as exc:
                return False, (str(exc) or "verb timeout")[:200], "timeout"
            except Exception as exc:
                return False, "", str(exc)[:300]
        return self._call(lambda: self._run_shell_verb(command, limit), limit)

    def _is_verb(self, command: str) -> bool:
        """Return True when the first token is a live cmd2 verb.

        Only an explicit ``do_*`` method counts: bare alias membership is
        not enough, because the alias target may re-enter ``default()``
        through another alias hop and silently run nothing (the scan
        steps died exactly that way — green "ok" with no execution).
        Tokens without a ``do_`` route to the raw shell, where system
        binaries (nmap, git, make, cp...) run for real.
        """
        try:
            token = shlex.split(command)[0]
        except (ValueError, IndexError):
            return False
        return bool(token) and not _SHELL_META.search(command) and callable(getattr(self.shell, f"do_{token}", None))

    def _run_shell_verb(self, command: str, timeout: float = 0.0) -> str:
        """Run a cmd2 verb on the calling thread and capture its stdout.

        Verbs stay on the operator thread (cmd2 is not thread-safe). The
        step timeout is enforced with a ``SIGALRM`` watchdog on the main
        thread when available; a hung verb raises ``TimeoutError`` so
        :meth:`_execute` can fail the step instead of stalling the chain.

        LazyOwn ``do_*`` methods print through Rich and usually return
        ``None``; capturing the buffer is what makes ``capture:`` and
        ``expect:`` work for verb steps.

        Args:
            command: The rendered verb line to execute.
            timeout: Wall-clock limit in seconds (0 disables).

        Returns:
            The captured stdout/stderr text.

        Raises:
            TimeoutError: When the watchdog fires before completion.
        """
        import contextlib
        import io
        import math

        alarm_seconds = max(0, int(math.ceil(float(timeout or 0.0))))
        use_alarm = (
            alarm_seconds > 0 and threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGALRM")
        )

        def _raise_timeout(_signum: int, _frame: Any) -> None:
            raise TimeoutError(f"verb timeout after {alarm_seconds}s: {command[:80]}")

        buffer = io.StringIO()
        previous_handler = None
        if use_alarm:
            previous_handler = signal.signal(signal.SIGALRM, _raise_timeout)
            signal.alarm(alarm_seconds)
        try:
            with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
                result = self.shell.onecmd(command)
        finally:
            if use_alarm:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, previous_handler or signal.SIG_DFL)
        text = buffer.getvalue()
        if not text.strip() and result not in (None, True, False):
            text = str(result)
        return text

    def _run_raw(self, command: str, timeout: float, allowed: frozenset[int] | set[int] = frozenset()) -> str:
        """Run an ordinary command through the shared safe shell primitive."""
        from core.safe_exec import safe_run_shell

        completed = safe_run_shell(
            command,
            allow=True,
            reason=f"YAML chain step: {command[:80]}",
            timeout=timeout,
        )
        output = ((completed.stdout or "") + (completed.stderr or "")).strip()
        if completed.returncode != 0 and completed.returncode not in allowed:
            extra = "" if not allowed else f" (expected one of {sorted(allowed)})"
            raise RuntimeError(f"exit {completed.returncode}{extra}: {output[-300:]}")
        return output

    @staticmethod
    def _call(callback: Callable[[], Any], timeout: float) -> tuple[bool, str, str]:
        """Run a callback in a worker thread and enforce the timeout."""
        executor = futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(callback)
        try:
            output = future.result(timeout=timeout)
            text = "" if output is None else str(output)
            return True, text, ""
        except (futures.TimeoutError, subprocess.TimeoutExpired):
            if not future.cancel():
                _LOG.warning(
                    "step exceeded %.1fs timeout; the worker is still running and cannot be "
                    "force-killed in-thread (raw-shell steps kill their process tree, a cmd2 "
                    "verb cannot). Treating the step as timed out.",
                    timeout,
                )
            return False, "", "timeout"
        except ChainStepBlocked:
            raise
        except Exception as exc:
            return False, "", str(exc)[:300]
        finally:
            executor.shutdown(wait=False, cancel_futures=True)


__all__ = ["ChainRunResult", "ChainRunner", "ReplanContext", "StepOutcome", "render_text"]


def _all_json_objects(text: str) -> list[dict[str, Any]]:
    """Return every top-level JSON object embedded in one output text."""
    objects: list[dict[str, Any]] = []
    text = str(text or "")
    decoder = json.JSONDecoder()
    position = 0
    while position < len(text):
        brace = text.find("{", position)
        if brace < 0:
            break
        try:
            value, end = decoder.raw_decode(text, brace)
        except ValueError:
            position = brace + 1
            continue
        position = max(end, brace + 1)
        if isinstance(value, dict):
            objects.append(value)
    return objects


def _load_json_events(path: str) -> list[dict[str, Any]]:
    """Parse one evidence file as a JSON array or JSON lines.

    Args:
        path: Evidence file path.

    Returns:
        The parsed field mappings; unparsable lines are skipped so a
        banner-polluted artefact still contributes its clean records.
    """
    events: list[dict[str, Any]] = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return events
    stripped = text.strip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
        except ValueError:
            return events
        return events
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return [parsed]
        except ValueError:
            return events
        return events
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events
