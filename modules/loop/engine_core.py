"""Engine core extracted from ``modules.lazy_loop``.

``LazyLoopEngine`` is the single event-driven orchestrator: it owns the
round loop, task lifecycle, guard and budget wiring, planner/worker
cycles and settlement. The contract mixins live in
``modules.loop.engine_*``; host-owned constants and helpers resolve
through ``_host()`` at call time so live config and test seams keep
working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any

from modules.loop.engine_goals import EngineGoalsMixin
from modules.loop.engine_proxy import EngineProxyMixin
from modules.loop.engine_reporting import EngineReportingMixin
from modules.loop.engine_tasks import EngineTaskMixin
from modules.loop.engine_verdict import EngineVerdictMixin
from modules.loop.tokens import register_llm_sink
from modules.loop.vocabulary import (
    ENGINE_DEFAULT_MAX_ROUNDS,
    ENGINE_DEFAULT_WORKER_ROUND_TIMEOUT_SEC,
    ENGINE_DEFAULT_WORKERS,
)
from modules.loop.worker_core import Worker


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


def _seed_trigger_store(trigger_store: Any) -> None:
    from modules.trigger_policy import seed_store

    seed_store(store=trigger_store)


def _merge_trigger_hits(scheduler_hits: list[dict], triggers: list[dict]) -> tuple[list[dict], list[dict]]:
    from modules.loop_triggers import merge_hits

    return merge_hits(scheduler_hits), merge_hits(triggers)


def _dispatch_triggered_agents(scheduler_hits: list[dict], **kwargs: Any) -> list[str]:
    from modules.loop.triggered_agent import dispatch_hits

    return dispatch_hits(scheduler_hits, **kwargs)


class LazyLoopEngine(
    EngineTaskMixin,
    EngineGoalsMixin,
    EngineVerdictMixin,
    EngineReportingMixin,
    EngineProxyMixin,
):
    """Single event-driven orchestrator: planner, workers, guard, enrich, retest.

    One human command (lazy_loop / auto_loop) invokes every operator-visible
    step internally: scope, asset, enrich, planner, frontier claim, worker
    tools, traffic, finding, retest, compaction, trace, report.
    """

    ORCHESTRATOR_CHAIN = (
        "lazy_task",
        "lazy_scope",
        "lazy_asset",
        "lazy_enrich",
        "lazy_planner",
        "lazy_frontier",
        "lazy_worker",
        "lazy_guard",
        "lazy_traffic",
        "lazy_finding",
        "lazy_retest",
        "lazy_compact",
        "lazy_trace",
        "lazy_report",
    )

    def __init__(self, shell=None) -> None:
        """Load shared stores."""
        self.assets = _host().AssetGraph()
        self.store = _host().TaskStore()
        self.task_id = ""
        self.graph = None
        self._stage_records: dict[str, dict] = {}
        self.debounce_sec = _host().DEFAULT_DEBOUNCE_SEC
        self.budget = _host().Budget(self.store)
        self.runtime = _host().RuntimeTracker(self.store)
        self.shell = shell
        self.proxy_gc_days = _host().PROXY_GC_DAYS
        self.proxy_gc_interval_sec = _host().PROXY_GC_INTERVAL_SEC
        self.proxy_gc_max_rows = _host().PROXY_GC_MAX_ROWS_PER_SWEEP
        self.max_concurrent = 0
        self.heartbeat_sec = _host().PLAN_HEARTBEAT_SEC
        self._last_intel_sync = 0.0
        self.profile_name = ""
        self.limits: dict = {}
        self.retest_limit = 3
        self.enrich_limit = 2
        self.enrich_cooldown_sec = 300.0
        self.worker_cap = 5
        self.intel_sync_interval = _host().INTEL_SYNC_INTERVAL_SEC
        self.wake_debounce_sec = _host().WAKE_DEBOUNCE_SEC
        self.sleeper_windows: tuple[str, ...] = ()
        self.round_sleep_sec = 0.0
        self.apply_profile("")
        self._run_defaults: dict = {}
        self._in_drain = False
        self.selfupdate_interval_sec = 24 * 3600.0
        self.triage_enabled = False
        self.triage = None
        try:
            from core.config import load_payload

            if bool((load_payload() or {}).get("loop_triage_enabled", False)):
                from modules.loop.triage_scheduler import TriageScheduler

                self.triage_enabled = True
                self.triage = TriageScheduler()
        except Exception:
            self.triage_enabled = False
            self.triage = None
        self.blindspot_enabled = False
        try:
            from core.config import load_payload as _load_payload_blindspot

            self.blindspot_enabled = bool((_load_payload_blindspot() or {}).get("loop_blindspot_enabled", False))
        except Exception:
            self.blindspot_enabled = False
        self._blindspot_last_round: dict[str, int] = {}

    def apply_profile(self, name: str = "") -> dict:
        """Apply one orchestrator profile to this engine.

        Args:
            name: Profile name; empty selects the active profile.

        Returns:
            The resolved profile mapping.
        """
        try:
            from modules import orchestrator_config

            profile = orchestrator_config.profile_config(name)
            self.profile_name = name or orchestrator_config.active_profile()
        except Exception:
            profile = {}
            self.profile_name = name or "default"
        resolved = dict(profile.get("limits") or {})
        self.limits = resolved
        self.debounce_sec = float(
            resolved.get("step_delay_sec", _host().DEFAULT_DEBOUNCE_SEC) or _host().DEFAULT_DEBOUNCE_SEC
        )
        try:
            from modules import orchestrator_config as _oc_pacing

            pacing_cfg = _oc_pacing.pacing()
        except Exception:
            pacing_cfg = {}
        self.sleeper_windows = tuple(str(window) for window in (pacing_cfg.get("sleeper_windows") or ()))
        try:
            self.round_sleep_sec = max(0.0, float(pacing_cfg.get("round_sleep_sec", 0.0) or 0.0))
        except (TypeError, ValueError):
            self.round_sleep_sec = 0.0
        self.heartbeat_sec = float(
            resolved.get("heartbeat_sec", _host().PLAN_HEARTBEAT_SEC) or _host().PLAN_HEARTBEAT_SEC
        )
        try:
            from core.config import load_payload as _load_payload_hb

            payload_hb = (_load_payload_hb() or {}).get("plan_heartbeat_seconds")
            if payload_hb not in (None, ""):
                self.heartbeat_sec = max(0.05, float(payload_hb))
        except (TypeError, ValueError, OSError):
            pass
        self.wake_debounce_sec = float(
            resolved.get("wake_debounce_sec", _host().WAKE_DEBOUNCE_SEC) or _host().WAKE_DEBOUNCE_SEC
        )
        self.intel_sync_interval = float(
            resolved.get("intel_sync_sec", _host().INTEL_SYNC_INTERVAL_SEC) or _host().INTEL_SYNC_INTERVAL_SEC
        )
        self.retest_limit = max(0, int(resolved.get("retest_limit", 3) or 0))
        self.enrich_limit = max(0, int(resolved.get("enrich_limit", 2) or 2))
        self.enrich_cooldown_sec = max(0.0, float(resolved.get("enrich_cooldown_sec", 300) or 300))
        self.worker_cap = max(1, int(resolved.get("worker_parallel_cap", 5) or 5))
        try:
            _host()._TARGET_LIMITER.grow_to(max(int(resolved.get("target_concurrency", 0) or 0), self.worker_cap))
        except Exception:
            pass
        self.worker_round_timeout_sec = max(
            0.0,
            float(
                resolved.get("worker_round_timeout_sec", ENGINE_DEFAULT_WORKER_ROUND_TIMEOUT_SEC)
                or ENGINE_DEFAULT_WORKER_ROUND_TIMEOUT_SEC
            ),
        )
        try:
            from modules import orchestrator_config as _oc

            self.engagement_mode = getattr(self, "engagement_mode", "") or _oc.engagement_mode()
        except Exception:
            self.engagement_mode = getattr(self, "engagement_mode", "") or "redteam"
        self._register_mediators()
        self._register_guardrails()
        return profile

    def _sleeper_round(self, activity) -> None:
        """Sleep inside a configured quiet window before the next round.

        Bounded chunks so cancellation stays responsive; the next call
        re-enters the window while it lasts.

        Args:
            activity: Activity log receiving the sleeper event.
        """
        if not self.sleeper_windows:
            return
        try:
            from modules.loop_guardrails import EdrPacer

            delay = EdrPacer.windows_delay(self.sleeper_windows)
        except Exception:
            return
        if delay <= 0.0:
            return
        try:
            activity.emit("loop", "sleeper", f"quiet window active — sleeping {delay:.0f}s")
        except Exception:
            pass
        time.sleep(delay)

    def bind_shell(self, shell) -> None:
        """Attach the live shell so workers route auto/addon verbs via it."""
        self.shell = shell

    def _register_mediators(self) -> None:
        """Publish loop-owned collaborators to the mediation hub."""
        try:
            from modules.mediation import MediationDomains, get_hub

            intel = get_hub().mediator_for(MediationDomains.INTEL)
            if intel is not None:
                intel.register_activity_log_factory(_host().ActivityLog)
        except Exception:
            return

    def _register_guardrails(self) -> None:
        """Configure the guardrail harness from the payload section."""
        try:
            from modules.guardrails import global_harness

            settings: dict = {}
            try:
                from core.config import load_payload

                section = (load_payload() or {}).get("orchestrator") or {}
                if isinstance(section, dict) and isinstance(section.get("guardrails"), dict):
                    settings = section["guardrails"]
            except Exception:
                settings = {}
            global_harness().configure(settings)
        except Exception:
            return

    def _run_round_guarded(self, task_id: str, round_index: int, workers: int, executor) -> dict | None:
        """Run one round under the core guardrail policy.

        Args:
            task_id: Task identifier.
            round_index: Round number stored in the round checkpoint.
            workers: Worker count for the round.
            executor: Optional executor override.

        Returns:
            The round summary or the warm-restart retry summary; None
            when the harness halted the round.
        """
        try:
            from modules.guardrails import TaskClass, global_harness

            return global_harness().run_guarded(
                TaskClass.CORE,
                self.run_round,
                task_id,
                workers=workers,
                executor=executor,
                key="loop.core_round",
                state={"task_id": task_id, "round": round_index},
            )
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            return None

    def _run_worker_guarded(self, worker: Worker, node: _host().ExplorationNode, executor) -> dict | None:
        """Run one worker intent under the mission guardrail policy.

        Args:
            worker: Worker bound to the intent.
            node: Claimed exploration intent.
            executor: Optional executor override.

        Returns:
            The worker outcome dict, or None when the harness refused
            or degraded the execution.
        """
        try:
            from modules.guardrails import TaskClass, global_harness

            return global_harness().run_guarded(TaskClass.MISSION, worker.execute, node, executor=executor)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            return None

    def ensure_target(self, task_id: str, target: str, reason: str = "") -> dict:
        """Register scope + asset for target like lazy_scope/lazy_asset."""
        target = (target or "").strip()
        if not target:
            return {}
        record = self.store.get(task_id) or {}
        kind = "ip"
        lowered = target.lower()
        if "/" in target and any(ch.isdigit() for ch in target):
            kind = "cidr"
        elif lowered.startswith("http"):
            kind = "url"
        elif "." in target and not any(ch.isdigit() for ch in target.replace(".", "")):
            kind = "subdomain"
        item = None
        if not any(s.get("value") == target for s in record.get("scope", [])):
            item = self.store.add_scope(task_id, kind, target, reason or "loop target")
        try:
            asset = self.assets.insert(
                kind if kind in ("ip", "cidr", "subdomain", "url") else "ip", target, task_id=task_id
            )
            asset_id = asset.asset_id
        except ValueError:
            asset_id = 0
        _host().ActivityLog(task_id).emit("engine", "lazy_scope", f"scope [{kind}]: {target} (asset #{asset_id})")
        return {"scope": item, "asset_id": asset_id, "kind": kind}

    def orchestrate(
        self,
        goal: str = "",
        task_id: str = "",
        target: str = "",
        max_rounds: int = ENGINE_DEFAULT_MAX_ROUNDS,
        workers: int = ENGINE_DEFAULT_WORKERS,
        timeout_sec: float = 0.0,
        executor=None,
    ) -> dict:
        """Single entry for lazy_loop + auto_loop: create, scope, run, report."""
        if task_id:
            record = self.store.get(task_id)
            if record is None:
                task_id = ""
        if not task_id:
            task_id = self.create_task(goal or f"engage {target or 'target'}")["task_id"]
        if target:
            self.ensure_target(task_id, target, "loop target")
        result = self.run(task_id, max_rounds=max_rounds, workers=workers, executor=executor, timeout_sec=timeout_sec)
        result["chain"] = list(self.ORCHESTRATOR_CHAIN)
        return result

    def blindspot_review(self, task_id: str) -> dict:
        """Run one blindspot review over the task and apply findings as hints.

        The review is one LLM pass over the task goal and bounded graph
        context (modules.lazy_blindspot). Every parsed finding becomes a
        hint through ``add_hint``, so the planner reads it the round
        after; goals and intents are never mutated. Never raises.

        Args:
            task_id: Task to review.

        Returns:
            Dict with ``findings`` (applied findings as dicts) and a
            short ``summary`` line; empty findings when the pool has no
            members, the reply does not parse or nothing is missing.
        """
        graph = _host().ExplorationGraph(task_id)
        activity = _host().ActivityLog(task_id)
        summary = "review skipped: no LLM members configured"
        applied: list[_host().BlindspotFinding] = []
        try:
            pool = _host().LlmPool()
            chain = _host().task_llm_chain(self.store, task_id)
            if pool.members() or chain:
                record = self.store.get(task_id) or {}
                context = _host().build_prompt_context(
                    task_id,
                    graph,
                    self.assets,
                    self.store,
                    budget=pool.context_budget(),
                )

                def _complete(prompt: str, max_tokens: int) -> str:
                    return pool.complete(
                        prompt,
                        max_tokens=max_tokens,
                        members=chain or None,
                        task_id=task_id,
                    )

                review = _host().BlindspotReview(_complete, lambda text: self.add_hint(task_id, text))
                applied = review.run(str(record.get("goal", "")), context)
                summary = f"review applied {len(applied)} hint(s)"
        except Exception as exc:
            summary = f"review failed: {str(exc)[:200]}"
        activity.emit("planner", "blindspot", summary)
        return {
            "findings": [
                {
                    "area": finding.area,
                    "risk": finding.risk,
                    "question": finding.question,
                    "suggestion": finding.suggestion,
                }
                for finding in applied
            ],
            "summary": summary,
        }

    def _sync_intel(self, task_id: str, activity: _host().ActivityLog, force: bool = False) -> dict:
        """Fuse loop artefacts into world model, findings and objectives.

        Runs the bidirectional bridge (``modules.lazy_bridge.sync_all``):
        facts and services flow into ``sessions/world_model.json``,
        findings into the campaign lifecycle, traffic into the recorder
        index and tasks to the C2 board. Throttled so long runs do not
        re-mirror every round; forced at terminal status.
        """
        now = _host()._now()
        if not force and self._last_intel_sync and now - float(self._last_intel_sync) < self.intel_sync_interval:
            return {}
        self._last_intel_sync = now
        try:
            from modules.lazy_bridge import sync_all

            summary = sync_all(progress=lambda text: activity.emit("intel", "sync-progress", text, intent_id=0))
        except Exception as exc:
            activity.emit("intel", "sync-fail", str(exc)[:200], intent_id=0)
            return {}
        world = summary.get("world", {}) if isinstance(summary, dict) else {}
        try:
            from modules import lazy_surface_diff

            diff = lazy_surface_diff.refresh(None)
            if diff.get("changed"):
                activity.emit(
                    "intel",
                    "surface-change",
                    f"surface diff: {len(diff['changes'])} change(s), hosts touched: "
                    f"{', '.join(lazy_surface_diff.changed_hosts(5))[:200]}",
                    intent_id=0,
                )
        except Exception:
            pass
        try:
            from modules.lazy_intel import fuse_routing_decisions as _fuse_routing
            from modules.lazy_orchestrator_feedback import adjust_from_usage as _adjust_priors
            from modules.lazy_orchestrator_feedback import export_dataset as _export_dataset

            fused = _fuse_routing(task_id)
            priors = _adjust_priors()
            dataset = _export_dataset() if force else {"rows": 0}
            summary["routing"] = {"fused": fused.get("fused", 0), "priors": priors.get("verbs", 0)}
            if force:
                summary["routing"]["dataset_rows"] = dataset.get("rows", 0)
        except Exception as exc:
            activity.emit("intel", "routing-fail", str(exc)[:200], intent_id=0)
        try:
            from core.config import load_payload as _load_payload_sentry
            from modules import scopesentry_sync as _sentry

            sentry = _sentry.sentry_config(_load_payload_sentry())
            if sentry.url:
                imported = _sentry.sync(sentry, self.assets, task_id=task_id)
                summary["scopesentry"] = imported
                activity.emit(
                    "intel",
                    "sync-scopesentry",
                    f"ScopeSentry {imported.get('tool')}: fetched={imported.get('fetched', 0)} "
                    f"inserted={imported.get('inserted', 0)} existing={imported.get('existing', 0)} "
                    f"rejected={imported.get('rejected', 0)}",
                    intent_id=0,
                )
        except Exception as exc:
            activity.emit("intel", "sync-scopesentry-fail", str(exc)[:200], intent_id=0)
        activity.emit(
            "intel",
            "sync",
            f"fused to world model: hosts={world.get('hosts', 0)} "
            f"services={world.get('services', 0)} facts={world.get('facts', 0)}; "
            f"findings and objectives mirrored",
            intent_id=0,
        )
        try:
            from modules.lazy_timeline import record_quiet as _round_snapshot

            snapshot = _round_snapshot()
            if snapshot.get("path"):
                summary["timeline_snapshot"] = str(snapshot["path"])
        except Exception:
            pass
        try:
            from modules.lazy_exposure import refresh_if_stale as _refresh_intel

            intel_account = str(_host().resolve_target(self.task_id, self.store, self.graph) or "")
            refreshed = _refresh_intel(intel_account) if intel_account else None
            if refreshed:
                summary["intel_report"] = str(refreshed)
        except Exception:
            pass
        return summary

    def _save_tokens_mode(self, task_id: str) -> bool:
        """Return True when the termination policy wraps up on token spend."""
        try:
            token = _host().token_guard(task_id)
        except Exception:
            return False
        return token.get("action") == "wrapup"

    def _sweep_leases(self, task_id: str) -> int:
        """Free expired claim leases and requeue their intents as pending.

        A lease that expired means its holder died mid-step; the node
        state goes back to pending so the next round can re-claim it.

        Args:
            task_id: Task whose leases are swept.

        Returns:
            Number of requeued intents.
        """
        store = _host()._lease_store()
        if store is None:
            return 0
        try:
            freed = store.sweep()
        except Exception:
            return 0
        requeued = 0
        for freed_task, node_id in freed:
            if freed_task != task_id:
                continue
            graph = _host().ExplorationGraph(task_id)
            node = graph.get(node_id)
            if node is None or node.kind != "intent" or node.state != "running":
                continue
            graph.set_state(node_id, "pending")
            _host().ActivityLog(task_id).emit("engine", "lease", f"intent #{node_id} lease expired; requeued")
            requeued += 1
        return requeued

    def _settle_deadline(self, task_id: str, activity: _host().ActivityLog) -> dict:
        """Drain and settle one task whose wall-clock budget expired.

        The final directive is emitted for the planner wrap-up, in-flight
        workers are counted for the drain decision and the timeout status is
        written with first-writer-wins so a concurrent ``done`` is preserved.

        Args:
            task_id: Task whose deadline expired.
            activity: Task activity log.

        Returns:
            The settle plan from :mod:`modules.loop.deadline`.
        """
        from modules.loop.deadline import final_directive, first_terminal, settle_plan

        inflight = len(getattr(self, "_worker_pool", {}) or {})
        plan = settle_plan(inflight, getattr(self, "settle_grace_sec", 90.0))
        activity.emit(
            "engine",
            "deadline",
            f"task deadline expired: {plan['action']} {plan['inflight']} in-flight worker(s), "
            f"grace {int(plan['grace_sec'])}s",
        )
        activity.emit("engine", "settle", final_directive())
        current = str((self.store.get(task_id) or {}).get("status", "") or "running")
        proposed = first_terminal(current, "timeout")
        if proposed != current:
            self.store.set_status(task_id, proposed)
        return plan

    def _adaptive_worker_budget(self, workers: int, pending_count: int) -> int:
        """Bound workers by frontier depth and configured cap.

        Args:
            workers: Requested worker count.
            pending_count: Pending intents currently in the frontier.

        Returns:
            At least one worker, never above ``worker_cap`` or requested
            ``workers``, and never more than pending work allows.
        """
        requested = max(1, int(workers))
        pending = max(1, int(pending_count))
        return max(1, min(self.worker_cap, requested, pending))

    def _run_stage(self, name: str, fn: Callable[[], Any], default: Any = None) -> Any:
        """Run one orchestration stage, recording its outcome.

        A raising stage stays fail-soft for the round but is never silent:
        the failure is stored in ``_stage_records`` and emitted through the
        ``stage_summary`` activity line, so ``loop_audit`` shows what
        degraded instead of a quietly empty round.

        Args:
            name: Stage identifier (``compact``, ``enrich``, ...).
            fn: Zero-argument callable performing the stage.
            default: Value returned when the stage raises.

        Returns:
            The stage value, or ``default`` when it raised.
        """
        started = time.time()
        try:
            value = fn()
        except Exception as exc:
            self._stage_records[name] = {
                "stage": name,
                "status": "failed",
                "ms": round((time.time() - started) * 1000.0, 1),
                "error": str(exc)[:200],
            }
            return default
        self._stage_records[name] = {
            "stage": name,
            "status": "ok",
            "ms": round((time.time() - started) * 1000.0, 1),
        }
        return value

    def _pre_round_gate(self, task_id: str) -> str:
        """Evaluate the paused/timeout/budget gate shared by run and run_round.

        Timeout and budget verdicts abort the runtime themselves; the
        paused verdict leaves aborting to the caller (run yields the loop,
        run_round returns a paused summary without aborting).

        Args:
            task_id: Task being evaluated.

        Returns:
            Empty string when the round may run, else ``"paused"``,
            ``"timeout"`` or ``"budget"``.
        """
        if (self.store.get(task_id) or {}).get("status") == "paused":
            return "paused"
        if self.store.expired(task_id):
            self.store.set_status(task_id, "timeout")
            self.runtime.abort(task_id, "timeout", "task deadline exceeded")
            return "timeout"
        check = self.budget.check(task_id)
        if not check.get("ok"):
            self.runtime.abort(task_id, "budget", str(check.get("reason", "")))
            return "budget"
        if self._save_tokens_mode(task_id):
            try:
                from modules.loop.tokens import TerminationPolicy, planner_affordable, shared_ledger

                verdict = planner_affordable(task_id, shared_ledger(), TerminationPolicy.from_orchestrator())
            except Exception:
                verdict = {}
            if verdict.get("action") == "wrapup":
                self.runtime.abort(task_id, "token_budget", f"forced wrap-up: {verdict.get('reason', '')}")
                return "token_budget"
        return ""

    def run_round(
        self,
        task_id: str,
        workers: int = ENGINE_DEFAULT_WORKERS,
        executor=None,
        pool: dict[int, Worker] | None = None,
    ) -> dict:
        """Run one orchestrated round invoking every subsystem in order.

        The worker phase is a continuous parallel pool: each worker thread
        claims the next pending intent until the frontier drains, instead of
        running one fixed batch per round. Deterministic scope-check, enrich,
        triggers/scheduler, agentic planner, worker tools
        (guard+intercept+traffic), finding report, retest, goals, compaction
        minor/major, evidence/traffic archive and notify fan-out wrap it.
        """
        gate = self._pre_round_gate(task_id)
        if gate:
            payload: dict = {
                "task_id": task_id,
                "new_intents": 0,
                "executed": 0,
                "results": [],
                "overview": _host().ExplorationGraph(task_id).overview(),
            }
            payload[gate] = True if gate != "budget" else str(self.budget.check(task_id).get("reason", ""))
            return payload
        self._stage_records = {}
        graph, activity, traffic, guard = self._parts(task_id)
        self.runtime.beat(task_id, workers)
        try:
            from modules.orchestrator_config import stage_enabled
        except Exception:

            def stage_enabled(_name: str) -> bool:
                return True

        maintain = self._run_stage(
            "compact",
            lambda: (
                _host().ColdCompactor(graph, activity).on_planner_round()
                if stage_enabled("compact")
                else {"triggered": "", "round_no": 0}
            ),
            {"triggered": "", "round_no": 0},
        )
        constraints = list((self.store.get(task_id) or {}).get("constraints", []))
        block = _host().constraint_block(constraints)
        if block:
            activity.emit("planner", "constraints", block[:500])
        enriched = self._run_stage(
            "enrich",
            lambda: (
                self._auto_enrich(task_id, graph, activity, limit=self.enrich_limit) if stage_enabled("enrich") else 0
            ),
            0,
        )
        trigger_store = _host().TriggerStore(task_id)
        scheduler_hits: list[dict] = []
        self._run_stage("trigger_seed", lambda: _seed_trigger_store(trigger_store))
        if stage_enabled("scheduler"):
            self._run_stage("trigger_service", trigger_store.ensure_service_trigger)
            self._run_stage("trigger_cve_hot", trigger_store.ensure_cve_hot_trigger)
            self._run_stage("trigger_ad_surface", trigger_store.ensure_ad_surface_trigger)
            scheduler_hits = self._run_stage(
                "scheduler",
                lambda: trigger_store.due(task_id, graph, activity, assets=self.assets, store=self.store),
                [],
            )
        triggers = self._run_stage("triggers", lambda: self._drain_triggers(task_id, graph), [])
        merged = self._run_stage(
            "trigger_merge",
            lambda: _merge_trigger_hits(scheduler_hits, triggers),
            (scheduler_hits, triggers),
        )
        scheduler_hits, triggers = merged
        for hit in scheduler_hits:
            triggers.append(hit)
            detail = f"trigger #{hit.get('id')} kind={hit.get('kind')}"
            if hit.get("kind") == "service" and hit.get("addons"):
                detail += f" addons={','.join(hit['addons'][:4])}"
            activity.emit("scheduler", "fire", detail)
        triggered_runs: list[str] = []
        if scheduler_hits and stage_enabled("triggered_agents"):
            triggered_runs = self._run_stage(
                "triggered_agents",
                lambda: _dispatch_triggered_agents(
                    scheduler_hits,
                    task_id=task_id,
                    graph=graph,
                    activity=activity,
                    store=self.store,
                    assets=self.assets,
                ),
                [],
            )
        planner = _host().Planner(task_id, self.assets, graph, activity, self.store)
        new_intents = planner.plan(triggers=triggers) if stage_enabled("planner") else []
        refined = planner.refine() if stage_enabled("planner") else {"dupe": 0, "covered": 0, "denied": 0, "capped": 0}
        self._maybe_blindspot(task_id, activity, stage_enabled, len(new_intents))
        frontier = _host().Frontier(graph)
        results: list[dict] = []
        if stage_enabled("workers"):
            import concurrent.futures as _futures

            budget = self._adaptive_worker_budget(workers, len(frontier.pending()))
            try:
                _host()._TARGET_LIMITER.grow_to(budget)
            except Exception:
                pass
            persistent = getattr(self, "_active_worker_pool", None)
            owns_pool = pool is None and persistent is None
            if pool is None:
                pool = persistent if persistent is not None else {}
            created: list[Worker] = []
            stop = threading.Event()
            round_deadline = time.time() + self.worker_round_timeout_sec if self.worker_round_timeout_sec > 0 else None

            def _get_worker(index: int) -> Worker:
                worker = pool.get(index)
                if worker is None:
                    worker = Worker(
                        f"worker-{index + 1}",
                        task_id,
                        self.assets,
                        graph,
                        activity,
                        traffic,
                        guard,
                        self.store,
                        shell=getattr(self, "shell", None),  # nosec B604 - LazyOwn shell object, not subprocess
                        ephemeral=owns_pool,
                    )
                    pool[index] = worker
                    created.append(worker)
                else:
                    worker.rebind(
                        self.assets,
                        graph,
                        activity,
                        traffic,
                        guard,
                        self.store,
                        shell=getattr(self, "shell", None),  # nosec B604 - LazyOwn shell object, not subprocess
                    )
                return worker

            def _worker_loop(index: int) -> list[dict]:
                """Continuously claim and execute intents until the frontier drains."""
                own: list[dict] = []
                worker = _get_worker(index)
                estimate_policy = None
                try:
                    from modules.loop.tokens import DEFAULT_WORKER_ESTIMATE_TOKENS, TerminationPolicy

                    estimate_policy = TerminationPolicy.from_orchestrator()
                    if int(estimate_policy.max_tokens_per_task) < DEFAULT_WORKER_ESTIMATE_TOKENS:
                        estimate_policy = None
                except Exception:
                    estimate_policy = None
                while not stop.is_set():
                    if _host().loop_exiting():
                        break
                    if round_deadline is not None and time.time() >= round_deadline:
                        break
                    try:
                        if not self.budget.check(task_id)["ok"]:
                            break
                    except Exception:
                        pass
                    try:
                        if self.store.expired(task_id):
                            break
                        if str((self.store.get(task_id) or {}).get("status", "")) == "paused":
                            break
                    except Exception:
                        pass
                    try:
                        verdict = _host().token_guard(task_id)
                        if verdict.get("action") != "continue":
                            activity.emit(
                                "engine",
                                "budget",
                                f"worker not started: {verdict.get('reason', 'token budget spent')}",
                            )
                            break
                        if estimate_policy is not None:
                            from modules.loop.tokens import shared_ledger, worker_affordable

                            verdict = worker_affordable(task_id, shared_ledger(), estimate_policy)
                            if verdict.get("action") != "continue":
                                activity.emit(
                                    "engine",
                                    "budget",
                                    f"worker not started: {verdict.get('reason', 'worker estimate over remaining budget')}",
                                )
                                break
                    except Exception:
                        pass
                    node = frontier.claim_next()
                    if node is None:
                        break
                    if self.store.killed(task_id, node.node_id):
                        self.graph.set_state(node.node_id, "stopped")
                        continue
                    outcome = self._run_worker_guarded(worker, node, executor)
                    if outcome is None:
                        outcome = {
                            "intent_id": node.node_id,
                            "worker": worker.name,
                            "facts": 0,
                            "assets": 0,
                            "findings": 0,
                            "state": "degraded",
                        }
                    own.append(outcome)
                    if str(outcome.get("state", "")) == "blocked":
                        break
                    worker.rebind(
                        self.assets,
                        graph,
                        activity,
                        traffic,
                        guard,
                        self.store,
                        shell=getattr(self, "shell", None),  # nosec B604 - LazyOwn shell object, not subprocess
                    )
                return own

            workers_exec = _futures.ThreadPoolExecutor(max_workers=budget)
            _host()._register_loop_executor(workers_exec)
            try:
                pending = {workers_exec.submit(_worker_loop, index): index for index in range(budget)}
                while pending:
                    try:
                        done, _ = _futures.wait(set(pending), timeout=1.0)
                    except KeyboardInterrupt:
                        stop.set()
                        for future in pending:
                            future.cancel()
                        raise
                    for future in done:
                        pending.pop(future, None)
                        try:
                            results.extend(future.result() or [])
                        except Exception as exc:
                            results.append({"error": str(exc)[:200]})
                    if _host().loop_exiting():
                        stop.set()
                        break
                    if pending and round_deadline is not None and time.time() >= round_deadline:
                        stop.set()
                        abandoned = len(pending)
                        for future in pending:
                            future.cancel()
                        pending.clear()
                        activity.emit(
                            "engine",
                            "watchdog",
                            f"round watchdog signalled {abandoned} worker(s) after "
                            f"{int(self.worker_round_timeout_sec)}s; collecting finished intents",
                        )
                        break
            finally:
                stop.set()
                _host()._unregister_loop_executor(workers_exec)
                try:
                    workers_exec.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
            if owns_pool:
                for worker in created:
                    worker.close()
            self._sleeper_round(activity)
            time.sleep(self.debounce_sec + self.round_sleep_sec)
        else:
            self._sleeper_round(activity)
            time.sleep(self.debounce_sec + self.round_sleep_sec)
        retested = (
            self._auto_retest(task_id, graph, activity, traffic, executor=executor, limit=self.retest_limit)
            if stage_enabled("retest")
            else 0
        )
        self._run_stage(
            "reporter",
            lambda: (
                _host().FindingService(task_id, graph, activity, self.store).apply_drafts()
                if stage_enabled("reporter")
                else 0
            ),
            0,
        )
        ingested = self.ingest_proxy_traffic(task_id) if stage_enabled("traffic_ingest") else 0
        self._maybe_proxy_gc()
        imported_inbox = self._maybe_import_inbox()
        update_info = self._maybe_selfupdate_check()
        if update_info.get("ok") and int(update_info.get("behind", 0) or 0) > 0:
            activity.emit(
                "engine",
                "selfupdate",
                f"update available: {update_info['behind']} commit(s) behind "
                f"origin/{update_info.get('branch', '')} "
                f"(lazy_selfupdate apply --yes)",
            )
        self._check_goals(task_id, graph, activity)
        compacted = {
            "compacted": 0,
            "mode": str(maintain.get("triggered") or "minor"),
            "round_no": maintain.get("round_no", 0),
        }
        self._run_stage(
            "evidence_export",
            lambda: _host().EvidenceStore(task_id).export(
                str(_host()._store_path(f"evidence_{task_id}_snapshot.json"))
            ),
        )
        self._run_stage("traffic_archive", lambda: traffic.archive(label=f"{task_id}_round"))
        self.budget.record_round(task_id)
        if stage_enabled("intel_sync"):
            self._run_stage("intel_sync", lambda: self._sync_intel(task_id, activity))
        _host().ActivityLog(task_id).emit(
            "engine",
            "round",
            f"new={len(new_intents)} executed={len(results)} "
            f"refined={sum(refined.values())} "
            f"enriched={enriched} retested={retested} "
            f"compacted={compacted.get('compacted', 0)} "
            f"proxy={ingested} inbox={imported_inbox} "
            f"sched={len(scheduler_hits)} triggered={len(triggered_runs)}",
        )
        if self._stage_records:
            _host().ActivityLog(task_id).emit(
                "engine",
                "stage_summary",
                json.dumps(self._stage_records, sort_keys=True)[:2000],
            )
        steps = [
            "lazy_scope",
            "lazy_asset",
            "lazy_enrich",
            "lazy_planner",
            "lazy_frontier",
            "lazy_worker",
            "lazy_guard",
            "lazy_traffic",
            "lazy_finding",
            "lazy_retest",
            "lazy_compact",
            "lazy_trace",
        ]
        return {
            "task_id": task_id,
            "new_intents": len(new_intents),
            "refined": refined,
            "executed": len(results),
            "results": results,
            "enriched": enriched,
            "retested": retested,
            "scheduler": scheduler_hits,
            "triggered": triggered_runs,
            "steps": steps,
            "overview": _host().ExplorationGraph(task_id).overview(),
        }

    def _maybe_blindspot(
        self,
        task_id: str,
        activity: _host().ActivityLog,
        stage_enabled,
        new_intents: int,
    ) -> None:
        """Run the blindspot review when the planner went quiet for a while.

        Fired only when the payload flag ``loop_blindspot_enabled`` is on,
        the blindspot stage is enabled and the planner proposed no new
        intents, at most once per ``_host().BLINDSPOT_ROUND_INTERVAL`` rounds. A
        review adds hints through the same path ``lazy_hint`` uses, so the
        planner reads them the round after; it never mutates goals.

        Args:
            task_id: Task being orchestrated.
            activity: Task activity log.
            stage_enabled: Stage toggle resolver from orchestrator config.
            new_intents: Intents the planner proposed this round.
        """
        if not self.blindspot_enabled or new_intents:
            return
        try:
            if not stage_enabled("blindspot"):
                return
        except Exception:
            pass
        rounds = self.budget.usage(task_id)["rounds"]
        last = self._blindspot_last_round.get(task_id, -1)
        if last >= 0 and rounds - last < _host().BLINDSPOT_ROUND_INTERVAL:
            return
        self._blindspot_last_round[task_id] = rounds
        if activity is not None:
            activity.emit(
                "planner",
                "blindspot",
                f"planner went quiet; running the blindspot review (round {rounds})",
            )
        self.blindspot_review(task_id)

    def _drain_triggers(self, task_id: str, graph: _host().ExplorationGraph) -> list[dict]:
        """Build planner triggers from activity after scheduler watermark."""
        try:
            records = _host().ActivityLog(task_id).read(50)
        except Exception:
            return []
        watermark = int(((self.store.get(task_id) or {}).get("sched", {}) or {}).get("last_trigger", 0))
        triggers: list[dict] = []
        for idx, record in enumerate(records[-10:]):
            kind = str(record.get("kind", ""))
            worker = str(record.get("worker", ""))
            trig_id = watermark + idx + 1
            if worker.startswith("worker-") and kind == "result":
                triggers.append({"kind": "done", "intent": record.get("intent_id", 0), "id": trig_id})
            elif kind == "verdict":
                triggers.append({"kind": "finding", "text": str(record.get("text", ""))[:200], "id": trig_id})
            elif worker == "human" and kind in ("hint", "intent", "goal"):
                triggers.append(
                    {
                        "kind": "hint" if kind == "hint" else kind,
                        "text": str(record.get("text", ""))[:200],
                        "id": trig_id,
                    }
                )
            elif kind == "hint-trigger":
                triggers.append({"kind": "hint", "text": str(record.get("text", ""))[:200], "id": trig_id})
            elif kind in ("cancelled", "intent-delete"):
                triggers.append(
                    {
                        "kind": "cancelled",
                        "intent": record.get("intent_id", 0),
                        "text": str(record.get("text", ""))[:300],
                        "id": trig_id,
                    }
                )
            elif kind == "enriched":
                triggers.append({"kind": "enriched", "text": str(record.get("text", ""))[:200], "id": trig_id})
            elif kind == "chain-step":
                triggers.append({"kind": "chain_step", "text": str(record.get("text", ""))[:200], "id": trig_id})
        seen: set[str] = set()
        unique: list[dict] = []
        for item in triggers:
            key = f"{item.get('kind')}:{item.get('intent', '')}:{str(item.get('text', ''))[:60]}"
            if key not in seen:
                seen.add(key)
                unique.append(item)
        out = unique[-5:]
        if out:
            self.runtime.note_trigger(task_id, max(int(t.get("id", watermark)) for t in out))
        return out

    def _auto_enrich(
        self, task_id: str, graph: _host().ExplorationGraph, activity: _host().ActivityLog, limit: int = 2
    ) -> int:
        """Enrich untested scoped assets and record facts for the planner."""
        record = self.store.get(task_id) or {}
        scope = record.get("scope", []) or []
        if not scope:
            return 0
        try:
            cooldown = _host()._load_json(_host()._store_path("enrich_cooldown.json"), {"seen": {}}).get("seen", {})
        except Exception:
            cooldown = {}
        now = _host()._now()
        fresh = {k: v for k, v in cooldown.items() if now - float(v or 0) < self.enrich_cooldown_sec}
        done = 0
        for asset in self.assets.untested_for(graph, scope, limit=limit):
            if str(asset.asset_id) in fresh:
                continue
            try:
                result = _host().enrich_asset(asset.value)
            except Exception:
                continue
            dns = result.get("dns", []) or []
            http = result.get("http", {}) or {}
            if not dns and not http:
                continue
            text = f"enrich {asset.kind} {asset.value}: dns={','.join(dns[:4])} http={http}"
            node = graph.add_node("fact", text[:600], state="done", meta={"enrich": True, "asset_id": asset.asset_id})
            graph.anchor(node.node_id, asset.asset_id)
            activity.emit("enricher", "enriched", text[:300], intent_id=0)
            fresh[str(asset.asset_id)] = now
            done += 1
        try:
            _host()._save_json(_host()._store_path("enrich_cooldown.json"), {"seen": fresh})
        except Exception:
            pass
        return done

    def _auto_retest(
        self,
        task_id: str,
        graph: _host().ExplorationGraph,
        activity: _host().ActivityLog,
        traffic: _host().TrafficLog,
        executor=None,
        limit: int = 3,
    ) -> int:
        """Automatically retest pending findings to a verdict."""
        done = 0

        def _gate(command: str) -> str:
            try:
                decision = _host().Guard(task_id).check("retest", command, source="retest")
            except Exception as exc:
                return f"guard unavailable: {exc}"
            if str(decision.get("action", "")) != "allow":
                return f"guard {decision.get('action')}: {decision.get('reason', '')}"
            from core.command_scope import command_scope_refusal

            def _check_host(host: str) -> str:
                allowed, reason = _host().scope_allows_target(task_id, self.store, host)
                return "" if allowed else f"scope {host}: {reason}"

            def _check_network(network: str) -> str:
                allowed, reason = _host().scope_allows_network(task_id, self.store, network)
                return "" if allowed else f"scope network {network}: {reason}"

            return command_scope_refusal(command, _check_host, _check_network)

        retester = _host().Retester(graph, activity, traffic, gate=_gate)
        for node in graph.list("finding", "pending")[: max(1, limit)]:
            try:
                retester.retest(node.node_id, executor=executor)
                done += 1
            except (KeyError, ValueError):
                continue
        return done

    def _veto_blocked_from_audit(self, task_id: str) -> int:
        """Turn the run's audit trail into planner feedback.

        A verb the guard or opsec gate blocked repeatedly this run is one the
        planner should stop proposing: it only burns rounds. This reads the
        audit timeline (traceability) and vetoes those bases in the durable
        failure memory the planner already consults, so the next loop avoids
        them. This is the traceability-to-process-improvement read side.
        Never raises.

        Returns:
            Number of verbs vetoed.
        """
        try:
            from modules.loop_audit import blocked_verbs

            verbs = blocked_verbs(task_id, min_count=3)
            if not verbs:
                return 0
            record = self.store.get(task_id) or {}
            scope = record.get("scope", []) or []
            target = next((str(s.get("value", "")) for s in scope if s.get("value")), "")
            if not target:
                return 0
            from modules.auto_loop_memory import FailureMemory

            memory = FailureMemory(_host()._store_path("failure_memory.json"))
            vetoed = 0
            for verb in verbs:
                memory.veto_base(target, verb)
                vetoed += 1
            memory.save()
            if vetoed:
                _host().ActivityLog(task_id).emit(
                    "planner", "veto", f"vetoed {vetoed} gate-blocked verb(s) from audit: {', '.join(verbs)}"
                )
            return vetoed
        except Exception:
            return 0

    def _absorb_campaign_lessons(self) -> int:
        """Absorb prior-campaign lessons into the RL Q-table and MoE before planning.

        Closes the loop-to-loop learning read side: the EpisodeReflection layer
        appends lessons to ``sessions/campaign_lessons.jsonl``, and this folds
        each new one into the RL/MoE priors exactly once (idempotent across
        loops via the ingestor's fingerprint ledger) so the next loop plans
        with what the last loop learned. Never raises.

        Returns:
            Number of newly absorbed lessons.
        """
        try:
            from modules.lesson_ingestor import ingest_new_campaign_lessons

            return ingest_new_campaign_lessons()
        except Exception:
            return 0

    def _extract_lessons(self, task_id: str) -> dict:
        """Distil and store one terminal task's lessons under the configured mode.

        Args:
            task_id: Task that just reached a terminal status.

        Returns:
            The lessons record (``mode``, ``extracted``, ``written``); an empty
            mapping when extraction failed.
        """
        try:
            from modules.loop import lessons

            result = lessons.record_task(task_id)
            if int(result.get("extracted", 0) or 0):
                _host().ActivityLog(task_id).emit(
                    "engine",
                    "lessons",
                    f"{result.get('written', 0)} new lesson(s) stored from "
                    f"{result.get('extracted', 0)} candidate(s) ({result.get('mode', '')})",
                )
            return result
        except Exception as exc:
            try:
                _host().ActivityLog(task_id).emit("engine", "lessons", f"lesson extraction failed: {str(exc)[:120]}")
            except Exception:
                pass
            return {}

    def _record_outcome(self, task_id: str) -> dict:
        """Persist the production/cost baseline of one terminal task.

        Args:
            task_id: Task that just reached a terminal status.

        Returns:
            The persisted outcome, or an empty mapping when it failed.
        """
        try:
            from modules.loop import task_outcome

            return task_outcome.persist(task_id)
        except Exception:
            return {}

    def _drain_drafts(self) -> list[str]:
        """Import Hermes/MCP objective drafts into the task board.

        Closes the ``lazy_drafts`` handoff: ``modules.lazy_bridge`` writes
        pending task drafts under ``sessions/lazy_drafts/`` whenever an
        objective reaches the cross-engine sync, and this is the read side.
        Each pending draft becomes a queued task (admitted on its own run, not
        this one) and is marked imported so one injection never spawns two
        tasks across loop restarts. Never raises; a missing or unwritable
        drafts directory simply yields no imports.
        """
        try:
            from modules import lazy_drafts

            return lazy_drafts.drain(self)
        except Exception:
            return []

    def _settle_objectives(self, task_id: str) -> None:
        """Settle every injected objective this task claimed this run.

        Closes the objective-queue loop: each ``objective <id>: ...`` intent
        the planner admitted is settled through
        ``modules.lazy_objective_queue`` based on the intent node's terminal
        state, so a proven objective is marked ``done`` and an unfinished one
        returns to ``pending`` for a later task. Never raises; a store that is
        absent or unwritable simply leaves the objective untouched.
        """
        try:
            from modules import lazy_objective_queue as _objq

            graph = _host().ExplorationGraph(task_id)
        except Exception:
            return
        marker = _host().Planner._OBJECTIVE_MARKER
        seen: set[str] = set()
        for node in graph.list("intent"):
            if not node.text.startswith(marker):
                continue
            objective_id = _objq.objective_ids_from_text(node.text)
            if not objective_id or objective_id in seen:
                continue
            seen.add(objective_id)
            success = str(getattr(node, "state", "")) == "done"
            try:
                _objq.settle(objective_id, task_id, success=success)
            except Exception:
                continue

    def _schedule_dreamer(self, task_id: str) -> None:
        """Run one opt-in Dreamer pass in the background after settlement.

        Args:
            task_id: Settled task identifier.
        """
        try:
            if not (self.store.get(task_id) or {}).get("dreamer"):
                return
            import threading

            def _pass() -> None:
                try:
                    from modules.loop import dreamer

                    dreamer.reflect(
                        task_id,
                        _host().ExplorationGraph(task_id),
                        _host().ActivityLog(task_id),
                        force=True,
                        store=self.store,
                    )
                except Exception:
                    pass

            threading.Thread(target=_pass, name=f"dreamer-{task_id}", daemon=True).start()
        except Exception:
            pass

    def _write_continuation(self, task_id: str, status: str) -> None:
        """Persist the task settlement as the target's continuation record.

        Closes the campaign blackboard loop: the wrap-up settlement, the
        confirmed findings and every still-open serial step land in
        ``sessions/continuations/<target>.json`` so the next task bound to
        the same target wakes with the unfinished work as planner
        candidates instead of re-running cold recon. Never raises; a
        missing target or unwritable store simply skips the record.
        """
        try:
            from modules import lazy_continuation

            record = self.store.get(task_id) or {}
            target = (_host().resolve_target(task_id, self.store, self.graph) or "").strip()
            if not target:
                return
            graph = _host().ExplorationGraph(task_id)
            findings = [
                node.text
                for node in graph.list("finding")
                if str(node.state) in ("confirmed",) or "reproduced" in str(node.meta.get("verdict", ""))
            ][-10:]
            settlement = ""
            for node in graph.list("fact"):
                if (node.meta or {}).get("wrapup"):
                    settlement = node.text
            todos = _host().TodoStore(task_id)
            next_steps = [str(item.get("text", "")) for item in todos.items if item.get("state") == "pending"]
            next_steps.extend(hint.text for hint in graph.list("hint", "pending"))
            credentials = self._handover_credentials(settlement, findings)
            lazy_continuation.save(
                target,
                task_id=task_id,
                goal=str(record.get("goal", "") or ""),
                status=status,
                settlement=settlement,
                findings=findings,
                next_steps=next_steps[:6],
                credentials=credentials,
                deviations=self._handover_deviations(task_id),
            )
        except Exception:
            return

    @staticmethod
    def _handover_deviations(task_id: str) -> list[str]:
        """Render recent loop deviations for the successor handover.

        Sapper-v2 appends a deviations section to every explore result so
        a successor honors how the plan actually moved instead of
        re-deriving it. This surfaces the same notes from the shared
        ledger (modules.lazy_deviations) for this task's scope. Never
        raises.

        Args:
            task_id: Task whose loop-scope deviations are rendered.

        Returns:
            Up to six ``planned -> actual (reason)`` lines, newest first.
        """
        try:
            from modules.lazy_deviations import DeviationLedger

            records = DeviationLedger().list(f"loop:{task_id}", limit=6)
            return [f"{row.planned} -> {row.actual} ({row.reason})" for row in records]
        except Exception:
            return []

    @staticmethod
    def _handover_credentials(settlement: str, findings: list[str]) -> list[str]:
        """Extract reusable ``user:pass`` hints for the successor handover.

        Reuses the shared credential parser over the settlement text and
        confirmed findings so a saturating worker's replacement inherits any
        credentials the run proved. Never raises.

        Args:
            settlement: The wrap-up settlement text.
            findings: Confirmed finding texts.

        Returns:
            A deduplicated list of ``user:pass`` strings (possibly empty).
        """
        try:
            from modules.reaction_bridge import find_credentials

            blob = "\n".join([settlement or "", *(findings or [])])
            seen: list[str] = []
            for cred in find_credentials(blob):
                user = str(cred.get("username", "")).strip()
                password = str(cred.get("password", "")).strip()
                if not user:
                    continue
                pair = f"{user}:{password}" if password else user
                if pair not in seen:
                    seen.append(pair)
            return seen[:10]
        except Exception:
            return []

    def _wrapup_summary(self, task_id: str, reason: str) -> str:
        """Task-level settlement: one bounded LLM turn persisted as a fact.

        Port of the final wrap-up round: at budget/timeout the engine
        writes back what it learned so the next operator or spawned task
        starts from knowledge, not a cold graph. Without a pool it is a
        no-op and the archived graph still carries everything.
        """
        try:
            graph = _host().ExplorationGraph(task_id)
            activity = _host().ActivityLog(task_id)
            pool = _host().LlmPool()
            chain = _host().task_llm_chain(self.store, task_id)
            if not pool.members() and not chain:
                return ""
            context = _host().build_prompt_context(
                task_id, graph, self.assets, self.store, budget=pool.context_budget(), top=8
            )
            try:
                from modules.loop.deadline import final_directive

                directive = final_directive() + "\n"
            except Exception:
                directive = ""
            prompt = (
                _host().settlement_prompt("planner", _host().task_settlement_reason(reason))
                + f"\n{directive}{context[:2000]}\n"
                "Reply with at most 6 short bullet lines: facts observed, "
                "coverage, open leads, recommended next steps."
            )
            reply = pool.complete(prompt, max_tokens=320, members=chain or None, task_id=task_id) or ""
            if not reply.strip():
                return ""
            node = graph.add_node(
                "fact",
                f"task wrap-up ({reason}): {_host()._strip_settlement_headers(reply)[:600]}",
                state="done",
                meta={"wrapup": True, "reason": reason},
            )
            activity.emit("planner", "wrap-up", node.text[:400])
            return node.text
        except Exception:
            return ""

    def run(
        self,
        task_id: str,
        max_rounds: int = ENGINE_DEFAULT_MAX_ROUNDS,
        workers: int = ENGINE_DEFAULT_WORKERS,
        executor=None,
        timeout_sec: float = 0.0,
    ) -> dict:
        """Drive rounds until goals met, frontier drains, or budget exhausts."""
        _host()._LOOP_EXIT.clear()
        self.task_id = task_id
        self.graph = _host().ExplorationGraph(task_id)
        self._run_defaults = {
            "max_rounds": max_rounds,
            "workers": workers,
            "executor": executor,
            "timeout_sec": timeout_sec,
        }
        self._drain_drafts()
        self._absorb_campaign_lessons()
        admission = self.admission_check(task_id)
        if not admission.get("admitted"):
            self._sync_c2_board([task_id])
            return {
                "task_id": task_id,
                "status": "queued",
                "rounds": 0,
                "detail": [],
                "archive": "",
                "traffic_archive": "",
                "overview": _host().ExplorationGraph(task_id).overview(),
                "admission": admission,
            }
        if timeout_sec:
            self.store.set_deadline(task_id, timeout_sec)
            self.budget.set_limits(task_id, timeout_sec=timeout_sec)
        persisted = (self.store.get(task_id) or {}).get("budget", {}) or {}
        if "max_rounds" not in persisted:
            self.budget.set_limits(task_id, max_rounds=max_rounds)
        try:
            register_llm_sink(task_id)
        except Exception:
            pass
        try:
            from modules.orchestrator_config import stage_enabled as _stage_reap

            if _stage_reap("reaper"):
                from modules.lazy_reaper import reap as reap_stale

                reap_stale(self.store)
        except Exception:
            pass
        self._worker_pool: dict[int, Worker] = {}
        self._active_worker_pool = self._worker_pool
        self.runtime.beat(task_id, workers)
        rounds = []
        last_results = []
        wake = _host()._wake_event(task_id)
        heartbeat = max(
            0.05, float(getattr(self, "heartbeat_sec", _host().PLAN_HEARTBEAT_SEC) or _host().PLAN_HEARTBEAT_SEC)
        )
        activity = _host().ActivityLog(task_id)
        wake.clear()
        try:
            round_index = 0
            deadline_settled = False
            while round_index < max(1, max_rounds):
                round_index += 1
                if _host().loop_exiting():
                    self.runtime.abort(task_id, "shutdown", "shell exit during run")
                    break
                if self.store.expired(task_id) and not deadline_settled:
                    deadline_settled = True
                    self._settle_deadline(task_id, activity)
                    self.runtime.abort(task_id, "timeout", "task deadline exceeded after settle drain")
                    break
                gate = self._pre_round_gate(task_id)
                if gate == "paused":
                    self.runtime.abort(task_id, "paused", "run loop yielded on pause")
                if gate:
                    break
                self._sweep_leases(task_id)
                summary = self._run_round_guarded(task_id, round_index, workers, executor)
                if summary is None:
                    self.runtime.abort(task_id, "degraded", "warm restart exhausted; round halted by guardrails")
                    break
                token_verdict = _host().token_guard(task_id)
                if token_verdict.get("action") == "wrapup":
                    self.runtime.abort(
                        task_id,
                        "token_budget",
                        f"save_tokens wrap-up: {token_verdict.get('reason', 'token budget spent')}",
                    )
                    break
                rounds.append({"new_intents": summary["new_intents"], "executed": summary["executed"]})
                last_results = list(summary.get("results", []) or [])
                engagement = self._engagement_decision(task_id, round_index, summary)
                if engagement == "handoff":
                    if not self._save_tokens_mode(task_id) and self._terminal_autopwn_fallback(
                        task_id, executor, activity
                    ):
                        self.store.set_status(task_id, "done")
                        self.runtime.abort(
                            task_id,
                            "autopwn_fallback",
                            "LLM struck out on the objective: terminal auto_pwn fallback obtained a shell",
                        )
                        break
                    self.store.set_status(task_id, "handoff")
                    self.runtime.abort(
                        task_id,
                        "handoff",
                        "objective progress struck out and auto_pwn fallback did not land a shell: "
                        "handoff drafted for operator review",
                    )
                    break
                if engagement == "pentest_proven" and self._goal_contract_met(task_id):
                    self.store.set_status(task_id, "done")
                    self.runtime.abort(task_id, "pentest_mode", "exploitability demonstrated; pentest mode stops")
                    break
                if self._goal_contract_met(task_id):
                    self.store.set_status(task_id, "done")
                    self.runtime.abort(task_id, "goal_met", "every goal done and evidence-proven")
                    break
                if summary["new_intents"] == 0 and summary["executed"] == 0 and self._goal_contract_met(task_id):
                    self.store.set_status(task_id, "done")
                    self.runtime.abort(task_id, "goal_met", "drained with proven goals")
                    break
                if round_index >= max(1, max_rounds):
                    break
                momentum = summary["new_intents"] > 0 or summary["executed"] > 0
                if momentum:
                    continue
                if wake.wait(timeout=heartbeat):
                    wake.clear()
                    time.sleep(self.wake_debounce_sec)
                    activity.emit("engine", "wake", f"new activity after round {round_index}; debounced planning")
                else:
                    activity.emit("engine", "heartbeat", f"{int(heartbeat)}s without activity; heartbeat re-plan")
        finally:
            _host()._drop_wake_event(task_id)
        record = self.store.get(task_id) or {}
        if _host().terminal_fallback_eligible(str(record.get("status", ""))) and not self._goals_met(task_id):
            if self._save_tokens_mode(task_id):
                self.store.set_status(task_id, "exhausted")
                self.runtime.abort(task_id, "token_budget", "save_tokens: clean wrap-up, no terminal fallback")
            elif self._terminal_autopwn_fallback(task_id, executor, activity):
                try:
                    current = str((self.store.get(task_id) or {}).get("status", ""))
                    if current and current != "done":
                        if current not in ("queued", "running"):
                            self.store.set_status(task_id, "running")
                        self.store.set_status(task_id, "done")
                except Exception:
                    pass
                self.runtime.abort(task_id, "autopwn_fallback", "terminal auto_pwn fallback obtained a shell")
            elif str(record.get("status", "")) == "running":
                self.store.set_status(task_id, "exhausted")
            record = self.store.get(task_id) or {}
        try:
            from modules.orchestrator_config import stage_enabled as _stage_enabled
        except Exception:

            def _stage_enabled(_name: str) -> bool:
                return True

        if record.get("status") in ("exhausted", "timeout", "handoff") and _stage_enabled("wrapup"):
            try:
                _host().Planner(
                    task_id, self.assets, _host().ExplorationGraph(task_id), _host().ActivityLog(task_id), self.store
                ).finalize(str(record.get("status", "")))
            except Exception:
                pass
            self._wrapup_summary(task_id, str(record.get("status", "")))
        if record.get("status") in ("done", "exhausted", "timeout", "handoff"):
            self._settle_objectives(task_id)
            self._veto_blocked_from_audit(task_id)
            self._write_continuation(task_id, str(record.get("status", "")))
            self._schedule_dreamer(task_id)
            self._extract_lessons(task_id)
            self._record_outcome(task_id)
        elif record.get("status") == "failed":
            self._extract_lessons(task_id)
            self._record_outcome(task_id)
        verdict: dict = {}
        if record.get("status") in ("done", "exhausted", "timeout", "handoff") and _stage_enabled("wrapup"):
            try:
                verdict = self._evaluate_goal(task_id)
            except Exception:
                verdict = {}
        archived = ""
        traffic_archive = ""
        if record.get("status") in ("done", "exhausted", "timeout"):
            if _stage_enabled("rl_feedback"):
                try:
                    from modules.loop_ai_bridge import ai_snapshot, rl_save

                    rl_save()
                    _host().ActivityLog(task_id).emit("ai", "snapshot", f"AI stack: {ai_snapshot()}")
                except Exception:
                    pass
            if _stage_enabled("intel_sync"):
                try:
                    self._sync_intel(task_id, _host().ActivityLog(task_id), force=True)
                except Exception:
                    pass
            try:
                archived = _host().TaskArchive().save(task_id).get("path", "") if _stage_enabled("archive") else ""
            except Exception:
                archived = ""
            if _stage_enabled("archive"):
                try:
                    package = self.export_evidence(task_id)
                    _host().ActivityLog(task_id).emit(
                        "archive", "evidence", f"evidence package: {package.get('path', '')}"
                    )
                except Exception:
                    pass
            try:
                traffic_archive = str(self.export_task_traffic(task_id).get("path", ""))
            except Exception:
                traffic_archive = ""
            try:
                if _stage_enabled("notify"):
                    _host().Notifier(self.store).emit(
                        task_id,
                        "task_status",
                        {
                            "status": record.get("status", ""),
                            "rounds": len(rounds),
                            "findings": len(_host().ExplorationGraph(task_id).list("finding")),
                        },
                    )
            except Exception:
                pass
            try:
                if _stage_enabled("report") and _host().ExplorationGraph(task_id).list("finding"):
                    self.export_findings_report(task_id)
            except Exception:
                pass
            try:
                if _stage_enabled("defense_validate"):
                    from modules.defense_stages import run_defense_validate

                    run_defense_validate(task_id)
            except Exception:
                pass
            try:
                if _stage_enabled("closedloop_tune"):
                    from modules.defense_stages import run_closedloop_tune

                    run_closedloop_tune(task_id)
            except Exception:
                pass
            try:
                if _stage_enabled("hunt_verify"):
                    from modules.defense_stages import run_hunt_verify

                    run_hunt_verify(task_id)
            except Exception:
                pass
            try:
                from modules.digest import build_engine_digest
                from modules.digest import worker_results_digest as _digest_rows
                from modules.digest import write_digest as _digest_write

                _graph_for_digest = _host().ExplorationGraph(task_id)
                shown_rows, blocked_rows = _digest_rows(last_results)
                findings_for_digest = [n.text for n in _graph_for_digest.list("finding")]
                facts_for_digest = [n.text for n in _graph_for_digest.list("fact")[-6:]]
                reactions_for_digest = []
                try:
                    from modules.reaction_bridge import load_reaction_triggers as _backlog

                    reactions_for_digest = [str(reaction.get("text", "")) for reaction in _backlog(task_id)]
                except Exception:
                    reactions_for_digest = []
                digest_path = _digest_write(
                    task_id,
                    build_engine_digest(
                        task_id,
                        str(record.get("status", "")),
                        len(rounds),
                        findings_for_digest,
                        facts_for_digest,
                        blocked_rows,
                        reactions_for_digest,
                    ),
                    _host().BASE_DIR / "sessions",
                )
                if digest_path:
                    _host().ActivityLog(task_id).emit("engine", "digest", f"operator digest: {digest_path}")
            except Exception:
                pass
            self._sync_c2_board([task_id])
        for worker in self._worker_pool.values():
            try:
                worker.close()
            except Exception:
                pass
        self._worker_pool = {}
        self._active_worker_pool = None
        result = {
            "task_id": task_id,
            "status": record.get("status", "done"),
            "rounds": len(rounds),
            "verdict": verdict,
            "detail": rounds,
            "archive": archived,
            "traffic_archive": traffic_archive,
            "overview": _host().ExplorationGraph(task_id).overview(),
        }
        try:
            from modules.orchestrator_config import sinks as _sinks
            from modules.sinks.findings import handoff as _ledger_handoff

            if bool(_sinks().get("findings", True)):
                result["handoff"] = _ledger_handoff(
                    task_id,
                    status=str(record.get("status", "")),
                    rounds=len(rounds),
                )
        except Exception as exc:
            _host().ActivityLog(task_id).emit("engine", "handoff", f"handoff draft failed: {str(exc)[:120]}")
        if not self._in_drain:
            self._in_drain = True
            try:
                drained = self.drain_queue(max_tasks=3)
            except Exception:
                drained = []
            finally:
                self._in_drain = False
            if drained:
                result["drained"] = [item.get("task_id", "") for item in drained]
        return result

    def _maybe_import_inbox(self) -> int:
        """Import traffic archives dropped in the recorder inbox.

        Returns:
            Number of imported exchanges (0 when the inbox is empty).
        """
        from modules import lazy_proxy as _proxy

        controller = _proxy.get_proxy()
        recorder = controller.recorder()
        if recorder is None:
            from modules.traffic_recorder import TrafficRecorder

            recorder = TrafficRecorder(controller.traffic_dir)
        try:
            summary = recorder.import_inbox()
        except Exception:
            return 0
        return int(summary.get("imported", 0) or 0)

    def _maybe_selfupdate_check(self) -> dict:
        """Report an available update at most once per interval.

        Returns:
            Check summary (empty when skipped).
        """
        path = _host()._store_path("selfupdate.json")
        state = _host()._load_json(path, {"last_check": 0.0})
        now = _host()._now()
        if now - float(state.get("last_check", 0.0) or 0.0) < float(self.selfupdate_interval_sec):
            return {}
        try:
            from modules.selfupdate import check as _check

            info = _check()
        except Exception as exc:
            info = {"ok": False, "error": str(exc)[:200]}
        _host()._save_json(path, {"last_check": now, "last_result": info})
        return info
