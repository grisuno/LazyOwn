"""Planner contract extracted from ``modules.lazy_loop``.

``Planner`` turns one task into ranked intents: it reads the exploration
graph, facts, findings and intel scores, applies the deterministic signal
rules, consults the LLM when the live gate allows it, and dedupes against
existing intents. Shared helpers, constants and policy hooks stay owned by
the host and resolve through ``_host()`` at call time so live config and
test seams keep working.

``modules.lazy_loop`` re-exports the class under its historical name.
"""

from __future__ import annotations

import json
import re

from modules.loop.vocabulary import (
    DEFAULT_PRIORITY,
    EXPLORATION_ACTIVE_STATES,
    EXPLORATION_TERMINAL_STATES,
    INTENT_OPEN_STATES,
    MAX_PRIORITY,
)

MAX_FAMILY_ATTEMPTS = 2


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class Planner:
    """Sole intent generator, woken on every graph change like the planner planner."""

    def __init__(
        self,
        task_id: str,
        assets: _host().AssetGraph,
        graph: _host().ExplorationGraph,
        activity: _host().ActivityLog,
        store: _host().TaskStore,
    ) -> None:
        """Bind planner to task collaborators."""
        self.task_id = task_id
        self.assets = assets
        self.graph = graph
        self.activity = activity
        self.store = store
        self.todos = _host().TodoStore(task_id)
        self._planning_wait = ""
        self._agentic_available = False
        self._passive_block = ""
        self._chains_block = ""

    def _coverage_pct(self) -> float | None:
        """Return scoped-asset coverage percentage, or ``None`` when unknown."""
        try:
            from modules.loop import coverage_ledger

            scope = (self.store.get(self.task_id) or {}).get("scope", []) or []
            assets = self.assets.scoped(scope)
            if not assets:
                return None
            covered = {
                str(item.get("asset", "")) for item in coverage_ledger.entries(self.task_id) if item.get("asset")
            }
            if not covered:
                return 0.0
            return round(100.0 * len(covered) / len(assets), 1)
        except Exception:
            return None

    def _quantitative_shortfall(self, goal_text: str) -> str:
        """Return a shortfall message when a measurable goal is not met yet.

        Args:
            goal_text: Goal sentence.

        Returns:
            A rejection reason for ``prove_goal``, or an empty string.
        """
        from modules.loop.planner_agent import quantitative_shortfall

        overview = self.graph.overview()
        return quantitative_shortfall(
            goal_text,
            int(overview.get("findings", 0) or 0),
            self._coverage_pct(),
        )

    def _agentic_enabled(self) -> bool:
        """Return whether the LLM planner may drive intent generation."""
        if not _host().live_llm_allowed():
            return False
        if _host().loop_engine_mode() == _host().LOOP_ENGINE_CLASSIC:
            return False
        try:
            from core.config import load_payload

            return bool((load_payload() or {}).get("loop_agentic_planner", True))
        except Exception:
            return True

    def _planner_model(self):
        """Return ``(pool, members)`` ordered for the planner."""

        pool = _host().LlmPool()
        chain = _host().task_llm_chain(self.store, self.task_id)
        members = chain or pool.members()
        if not members:
            return pool, []
        try:
            from core.config import load_payload

            preferred = str((load_payload() or {}).get("llm_backend", "") or "").strip().lower()
        except Exception:
            preferred = ""
        ordered = sorted(
            members,
            key=lambda member: (
                0 if preferred and str(member.get("model", "")).partition(":")[0].strip().lower() == preferred else 1,
                -int(member.get("priority", 0) or 0),
            ),
        )
        return pool, ordered

    def _planner_system_prompt(self) -> str:
        """Return the planner agent contract with its tool catalogue."""
        from modules.loop.boundary import data_rules_tail
        from modules.loop.harness_prompts import artifact_tail, effective

        goal = str((self.store.get(self.task_id) or {}).get("goal", ""))[:300]
        body = effective("planner", {"Goal": goal})
        return body + data_rules_tail(body) + artifact_tail(str(_host()._store_path(f"work/{self.task_id}")))

    def _command_catalog(self) -> str:
        """Return a compact list of commands the loop may actually route.

        The planner used to invent verbs (``bloodhound_zip_export``) because
        it was told to name commands without seeing the catalogue. Advertising
        the enabled CLI verbs and automation verbs keeps suggestions inside
        the real command surface.

        Returns:
            Comma-separated command names, bounded for prompt size.
        """
        names: list[str] = []
        try:
            from modules.lazy_cli_bridge import cli_catalog_for_phase

            phase_catalog = cli_catalog_for_phase(limit=48)
            if phase_catalog:
                names.extend(part.strip() for part in phase_catalog.split(",") if part.strip())
        except Exception:
            pass
        try:
            from modules.auto_registry import verbs as _auto_verbs

            for verb in _auto_verbs():
                if verb not in names:
                    names.append(verb)
        except Exception:
            pass
        return ", ".join(names[:64]) or "(catalog unavailable)"

    def _attempted_family_map(self) -> dict[str, str]:
        """Map action family -> latest attempt description for this task.

        A family that ran only once stays retryable so a model can correct
        a rejected invocation (bad flag, wrong argument) instead of being
        locked out by its own first mistake; two attempts or a terminal
        intent retire the family.

        Returns:
            Family slug to ``"<state>: <summary>"`` or ``"executed: <cmd>"``.
        """
        attempts: dict[str, str] = {}
        hard: set[str] = set()
        try:
            for node in self.graph.list("intent"):
                if node.state not in ("done", "blocked", "exhausted", "timeout", "failed"):
                    continue
                family = _host().action_family(node.text)
                if family:
                    hard.add(family)
                    attempts.setdefault(family, f"{node.state}: {node.text[:90]}")
        except Exception:
            pass
        counts: dict[str, int] = {}
        latest: dict[str, str] = {}
        try:
            for record in self.activity.read(10000):
                if str(record.get("kind", "")) != "tool":
                    continue
                text = str(record.get("text", ""))
                command = text.split("] ", 1)[1] if "] " in text else text
                family = _host().action_family(command)
                if family:
                    counts[family] = counts.get(family, 0) + 1
                    latest[family] = command
        except Exception:
            pass
        for family, count in counts.items():
            if family in hard or family in attempts:
                continue
            if count >= MAX_FAMILY_ATTEMPTS:
                attempts[family] = f"executed: {latest[family][:90]}"
        return attempts

    def _planner_toolset(self, created: list, existing: set[str]) -> dict:
        """Bind planner tools to this task's graph via the planner contract."""
        from modules.loop.planner_agent import build_toolset

        return build_toolset(self, created, existing)

    def _one_shot_plan(self, pool, members, tools, coverage_block: str, todo_block: str) -> str:
        """Run the planner one-shot contract with the situation in prompt."""
        from modules.loop.planner_agent import one_shot_plan

        return one_shot_plan(self, pool, members, tools, coverage_block, todo_block)

    def _agentic_plan(self, goals, existing: set[str], triggers) -> list:
        """Run the planner agent contract and queue intents."""
        from modules.loop.planner_agent import agentic_plan

        return agentic_plan(self, goals, existing, triggers)

    def _constraints(self) -> list[dict]:
        """Return task constraints visible to the planner."""
        record = self.store.get(self.task_id) or {}
        return [
            c
            for c in record.get("constraints", [])
            if str((c or {}).get("scope", "both") or "both") in ("planner", "both")
        ]

    def _denied(self, text: str) -> str:
        """Return matching deny constraint text or empty string."""
        lowered = (text or "").lower()
        for item in self._constraints():
            if item.get("type") == "deny" and item.get("text", "").lower() in lowered:
                return str(item.get("text"))
        return ""

    def _budget_is_tight(self, token_verdict: dict) -> bool:
        """Return whether the task has little spendable token budget left."""
        if str(token_verdict.get("action", "continue")) != "continue":
            return True
        limits = token_verdict.get("limits") or {}
        try:
            cap = int(limits.get("max_tokens_per_task", 0) or 0)
            reserve = int(limits.get("wrapup_reserve", 0) or 0)
            used = int((token_verdict.get("used") or {}).get("total", 0) or 0)
        except (TypeError, ValueError):
            return False
        if cap <= 0:
            return False
        try:
            from modules.loop.tokens import estimate_worker_tokens, shared_ledger

            estimate = estimate_worker_tokens(shared_ledger(), self.task_id)
        except Exception:
            estimate = 50_000
        remaining = max(0, cap - reserve - used)
        return remaining <= max(estimate * 2, estimate + 1_000)

    def _rank_candidates(self, candidates: list, token_verdict: dict | None = None) -> list:
        """Order candidates by priority, or by cost when budget is tight.

        Args:
            candidates: Candidate tuples ``(summary, asset_ids, parents, priority)``.
            token_verdict: Token guard verdict for this task.

        Returns:
            Ranked candidate list. On low budget the cheapest estimate comes
            first, with priority breaking ties; otherwise priority wins.
        """
        if not candidates:
            return []
        if not self._budget_is_tight(token_verdict or {}):
            return sorted(candidates, key=lambda cand: cand[3], reverse=True)
        try:
            from modules.loop.tokens import estimate_candidate_tokens, shared_ledger

            ledger = shared_ledger()
            ranked = sorted(
                candidates,
                key=lambda cand: (
                    estimate_candidate_tokens(cand[0], ledger, self.task_id),
                    -cand[3],
                    -len(cand[0]),
                ),
            )
            if ranked:
                self.activity.emit(
                    "planner",
                    "budget",
                    f"cost-ranked {len(ranked)} candidate(s) under tight token budget",
                )
            return ranked
        except Exception:
            return sorted(candidates, key=lambda cand: cand[3], reverse=True)

    def _fact_gate_candidates(self, candidates: list) -> list:
        """Defer foothold-dependent candidates until a foothold fact exists.

        Implements the fact-gated todolist contract: a lateral, privesc or
        exfil candidate is held back until the engagement proves a foothold, so
        the planner advances in evidence order instead of queueing steps that
        cannot yet succeed. The initial-access candidate carries no foothold
        dependency, so it is never deferred. Fail-open: any error returns the
        candidates unchanged so the planner never stalls on a gate fault.

        Args:
            candidates: ``(summary, asset_ids, parents, priority)`` tuples.

        Returns:
            The candidates cleared to dispatch this round.
        """
        try:
            from modules.fact_gated_todolist import gate

            target = _host().resolve_target(self.task_id, self.store, self.graph)
            proven = _host()._target_foothold_proven(target, self.task_id)
            facts = {str(node.text).lower() for node in self.graph.list("fact")}
            facts.update(str(node.text).lower() for node in self.graph.list("finding"))
            if proven:
                facts.add("foothold")
            items = [
                {
                    "idx": index,
                    "summary": cand[0],
                    "requires": ["foothold"] if _host()._foothold_dependent_intent(cand[0]) else [],
                }
                for index, cand in enumerate(candidates)
            ]
            result = gate(items, facts)
            for blocked in result["blocked"]:
                summary = str(blocked["item"].get("summary", ""))
                missing = ", ".join(blocked["missing"])
                self.activity.emit("planner", "fact-gate", f"deferred '{summary[:80]}': waiting for {missing}")
            allowed = {item["idx"] for item in result["ready"]}
            return [cand for index, cand in enumerate(candidates) if index in allowed]
        except Exception:
            return candidates

    def plan(self, triggers: list[dict] | None = None) -> list[_host().ExplorationNode]:
        """Emit 0..N intents from current situation; most wakeups emit zero.

        Faithful to Lazy planner: stall-guard forces at least one intent
        when goals are unmet and nothing is open/running; goalless tasks
        never enter the planner; deny constraints block candidates;
        the tool catalog gates intent/goal writing per agent lane.
        """
        record = self.store.get(self.task_id) or {}
        if record.get("status") == "paused":
            return []
        if self.store.expired(self.task_id):
            self.store.set_status(self.task_id, "timeout")
            return []
        trigger_kinds = ",".join(str(t.get("kind", "")) for t in (triggers or [])) or "none"
        self.activity.emit(
            "planner",
            "wake",
            f"planner wake (triggers={trigger_kinds}, open/running intents="
            f"{len([n for n in self.graph.list('intent') if n.state in ('open', 'running')])})",
        )
        tools = set(_host().ToolCatalog().bindings("planner").get("planner", []))
        if tools and "intent" not in tools:
            self.activity.emit("planner", "binding", "intent tool unbound from planner lane; no intents emitted")
            return []
        goals = self.graph.list("goal")
        if goals and all(g.state == "done" for g in goals):
            return []
        if not goals:
            intents = self.graph.list("intent")
            active = [n for n in intents if n.state in ("pending", "open", "running")]
            if not active:
                self.store.set_status(self.task_id, "done")
            return []
        existing = {n.text for n in self.graph.list("intent")}
        agentic_ran = False
        self._planning_wait = ""
        self._passive_block = ""
        self._chains_block = ""
        try:
            from modules.loop import passive_signals

            self._passive_block = passive_signals.planner_block(self.task_id)
        except Exception:
            self._passive_block = ""
        try:
            from modules.loop import chain_perceptor

            self._chains_block = chain_perceptor.render_block(
                chain_perceptor.perceive(self.graph, credentials=self._chain_credentials())
            )
        except Exception:
            self._chains_block = ""
        pre_token = _host().token_guard(self.task_id)
        self._agentic_available = False
        if pre_token.get("action") != "deterministic_only" and self._agentic_enabled():
            agentic_ran = True
            agentic_created = self._agentic_plan(goals, existing, triggers)
            if agentic_created:
                if all(g.state == "done" for g in self.graph.list("goal")):
                    return []
                return agentic_created
        if pre_token.get("action") != "deterministic_only" and agentic_ran and self._agentic_available:
            active = [n for n in self.graph.list("intent") if n.state in ("pending", "open", "running")]
            if self._planning_wait:
                self.activity.emit("planner", "waiting", self._planning_wait[:300])
                return []
            if active:
                return []
            self.activity.emit(
                "planner",
                "stalled",
                "planner round produced no dispatchable work; retrying once with the observed queue",
            )
            recovery = self._agentic_plan(
                goals,
                existing,
                list(triggers or []) + [{"kind": "planning_recovery", "detail": "no dispatchable work"}],
            )
            if recovery:
                return recovery
            if self._planning_wait:
                self.activity.emit("planner", "waiting", self._planning_wait[:300])
                return []
            self.activity.emit(
                "planner",
                "stalled",
                "no dispatchable work and no validated wait; deterministic planner takes over",
            )
        created: list[_host().ExplorationNode] = []
        candidates = self._candidates()
        initial_access = self._initial_access_candidate(existing)
        if initial_access is not None:
            candidates.insert(0, initial_access)
        token_verdict = _host().token_guard(self.task_id)
        candidates = self._rank_candidates(candidates, token_verdict)
        if token_verdict.get("action") == "deterministic_only":
            self.activity.emit(
                "planner",
                "budget",
                f"token budget spent ({token_verdict.get('reason', '')}); deterministic planning only",
            )
        elif not agentic_ran:
            candidates.extend(self._llm_candidates(existing))
        if _host()._loop_fact_gate():
            candidates = self._fact_gate_candidates(candidates)
        attempted_families = self._attempted_family_map()
        filtered_candidates = []
        for candidate in candidates:
            family = _host().action_family(candidate[0])
            if family and family in attempted_families:
                self.activity.emit(
                    "planner",
                    "dedupe",
                    f"skip already-attempted family '{family}': {str(candidate[0])[:100]}",
                )
                continue
            filtered_candidates.append(candidate)
        candidates = filtered_candidates
        for summary, asset_ids, parents, priority in candidates:
            if summary in existing:
                continue
            family = _host().action_family(summary)
            if family and family in attempted_families:
                self.activity.emit(
                    "planner",
                    "dedupe",
                    f"skip already-attempted family '{family}': {summary[:100]}",
                )
                continue
            denied = self._denied(summary)
            if denied:
                self.activity.emit("planner", "skip", f"blocked by deny constraint '{denied}': {summary}")
                continue
            node = self.graph.add_node("intent", summary, priority=priority)
            origin = self._origin_fact()
            self.graph.add_edge(origin, node.node_id, "spawns")
            for parent in parents:
                self.graph.add_edge(parent, node.node_id, "derived_from")
            for asset_id in asset_ids:
                self.graph.anchor(node.node_id, asset_id)
            created.append(node)
            self.activity.emit("planner", "intent", f"#{node.node_id} {summary}", intent_id=node.node_id)
            if len(created) >= _host().MAX_INTENTS_PER_ROUND:
                break
        if triggers:
            brief = "; ".join(str(t.get("kind", t)) for t in triggers[:5])[:300]
            self.activity.emit("planner", "trigger", f"round fired by: {brief}")
        if not created:
            active = [n for n in self.graph.list("intent") if n.state in ("pending", "open", "running")]
            if active:
                return []
            stall = self._stall_intent(existing)
            if stall is not None and _host().action_family(stall[0]) in attempted_families:
                self.activity.emit(
                    "planner",
                    "dedupe",
                    f"stall-guard suppressed: family '{_host().action_family(stall[0])}' already attempted",
                )
                stall = None
            if stall is not None:
                summary, asset_ids, parents, priority = stall
                node = self.graph.add_node("intent", summary, priority=priority)
                origin = self._origin_fact()
                self.graph.add_edge(origin, node.node_id, "spawns")
                for parent in parents:
                    self.graph.add_edge(parent, node.node_id, "derived_from")
                for asset_id in asset_ids:
                    self.graph.anchor(node.node_id, asset_id)
                self.activity.emit(
                    "planner", "intent", f"stall-guard #{node.node_id} {summary}", intent_id=node.node_id
                )
                created.append(node)
        return created

    def refine(self) -> dict:
        """Re-plan pending intents against fresh outcomes, like plan refinement.

        Runs after :meth:`plan` every round: drops duplicate pending intents,
        settles intents covered by terminal work on the same assets, blocks
        intents hit by new deny constraints, and caps pending overflow by
        lowest priority. Every transition is emitted so the operator and
        the dataset see what the re-plan changed.

        Returns:
            Counts by refine action (dupe, covered, denied, capped).
        """
        summary = {"dupe": 0, "covered": 0, "denied": 0, "capped": 0}

        def _signature(text: str) -> str:
            from modules.loop.intent_text import normalize_intent

            return normalize_intent(text)

        pending = [n for n in self.graph.list("intent") if n.state in INTENT_OPEN_STATES]
        seen: dict[str, _host().ExplorationNode] = {}
        for node in sorted(pending, key=lambda n: n.node_id):
            sig = _signature(node.text)
            if sig and sig in seen:
                self.graph.set_state(node.node_id, "exhausted")
                self.activity.emit(
                    "planner",
                    "refine",
                    f"dupe of #{seen[sig].node_id} -> exhausted: {node.text[:120]}",
                    intent_id=node.node_id,
                )
                summary["dupe"] += 1
                continue
            if sig:
                seen[sig] = node
        pending = [n for n in self.graph.list("intent") if n.state in INTENT_OPEN_STATES]
        terminal_asset_sets = []
        for node in self.graph.list("intent"):
            if node.state in EXPLORATION_TERMINAL_STATES:
                terminal_asset_sets.append(
                    (node.node_id, set(self.graph.anchors_for(node.node_id)), _signature(node.text))
                )
        for node in pending:
            denied = self._denied(node.text)
            if denied:
                self.graph.set_state(node.node_id, "blocked")
                self.activity.emit(
                    "planner",
                    "refine",
                    f"deny constraint '{denied}' -> blocked: {node.text[:120]}",
                    intent_id=node.node_id,
                )
                summary["denied"] += 1
                continue
            anchors = set(self.graph.anchors_for(node.node_id))
            if not anchors:
                continue
            sig = _signature(node.text)
            for terminal_id, terminal_anchors, terminal_sig in terminal_asset_sets:
                if (
                    terminal_anchors
                    and terminal_anchors <= anchors
                    and (not sig or terminal_sig == sig or not terminal_sig)
                ):
                    self.graph.set_state(node.node_id, "exhausted")
                    self.activity.emit(
                        "planner",
                        "refine",
                        f"covered by terminal #{terminal_id} -> exhausted: {node.text[:120]}",
                        intent_id=node.node_id,
                    )
                    summary["covered"] += 1
                    break
        pending = [n for n in self.graph.list("intent") if n.state in INTENT_OPEN_STATES]
        if self._budget_is_tight(_host().token_guard(self.task_id)):
            try:
                from modules.loop.tokens import estimate_candidate_tokens, shared_ledger

                ledger = shared_ledger()
                pending = sorted(
                    pending,
                    key=lambda n: (estimate_candidate_tokens(n.text, ledger, self.task_id), n.priority, -n.node_id),
                )
            except Exception:
                pending = sorted(pending, key=lambda n: (n.priority, -n.node_id))
        else:
            pending = sorted(pending, key=lambda n: (n.priority, -n.node_id))
        overflow = pending[: max(0, len(pending) - _host().REFINE_MAX_PENDING)]
        for node in overflow:
            self.graph.set_state(node.node_id, "exhausted")
            self.activity.emit(
                "planner",
                "refine",
                f"pending overflow (cap {_host().REFINE_MAX_PENDING}) -> exhausted: {node.text[:120]}",
                intent_id=node.node_id,
            )
            summary["capped"] += 1
        return summary

    def _origin_fact(self) -> int:
        """Return origin fact id, creating it once."""
        facts = self.graph.list("fact")
        for node in facts:
            if node.meta.get("origin"):
                return node.node_id
        node = self.graph.add_node("fact", "task origin", state="done", meta={"origin": True})
        return node.node_id

    def _ledger_fresh_summary(self, summary: str) -> bool:
        """Return True when this proposal already ran fresh on its target.

        The freshness ledger keys proposals through the same
        :func:`lazy_ledger.key_from_command` contract the routing sink
        records terminal outcomes with, so one executed ``lazy_addon
        run <name>`` silences its planner copy for the whole window.

        Args:
            summary: Candidate command-line intent.

        Returns:
            True when the pair already ran inside its TTL window.
        """
        try:
            from modules.lazy_ledger import fresh as ledger_fresh
            from modules.lazy_ledger import key_from_command

            verb_key, target_key = key_from_command(summary, "").split("|", 1)
            return bool(target_key) and bool(ledger_fresh(verb_key, target_key))
        except Exception:
            return False

    def _current_phase(self) -> str:
        """Return the canonical kill-chain phase, blank on failure."""
        try:
            from modules.killchain import KillChain

            return str(KillChain.current_phase() or "").strip().lower()
        except Exception:
            return ""

    def _target_services(self, target: str) -> list[str]:
        """Return discovered service names for the target from the world model."""
        try:
            from modules.world_model import read_state_dict

            raw = read_state_dict(_host().SESSIONS_DIR / "world_model.json")
            entry = (raw.get("hosts", {}) or {}).get(target, {}) or {}
            services: list[str] = []
            for svc in entry.get("services", []) or []:
                if isinstance(svc, dict):
                    name = svc.get("name") or svc.get("service")
                    if name:
                        services.append(str(name))
                elif isinstance(svc, str):
                    services.append(svc)
            return services
        except Exception:
            return []

    @staticmethod
    def _os_hint(target: str = "") -> str:
        """Resolve the target platform from payload, world model or os.json.

        The payload ``os_id`` is the operator's explicit setting and wins
        when present. Otherwise the ping-derived evidence (world-model
        ``os_hint`` for this target, then ``sessions/os.json``) fills the
        gap, so selectors that gate on Windows (BloodHound, HorusEye) fire
        on a target whose OS was inferred by the loop rather than written
        back to payload.json.
        """
        try:
            from core.config import load_payload

            os_id = str((load_payload() or {}).get("os_id", "") or "").strip()
            hint = {"1": "linux", "2": "windows"}.get(os_id, "")
            if hint:
                return hint
        except Exception:
            pass
        if target:
            try:
                from modules.world_model import read_state_dict

                raw = read_state_dict(_host().SESSIONS_DIR / "world_model.json")
                entry = (raw.get("hosts", {}) or {}).get(target, {}) or {}
                hint = str(entry.get("os_hint", "") or "").strip().lower()
                if "win" in hint:
                    return "windows"
                if "lin" in hint or "nix" in hint or "unix" in hint:
                    return "linux"
            except Exception:
                pass
        try:
            from modules.beacon_loop import _platform_from_os_json

            return _platform_from_os_json(_host().SESSIONS_DIR) or ""
        except Exception:
            return ""

    _ACTION_MARKER = "run action: "

    def _selector_candidates(self) -> list[tuple[str, list[int], list[int], int]]:
        """Propose intents from the shared selector brain.

        The one cascade in ``modules.selection`` scores every strategy
        (chains, and as they migrate: playbooks, adversary emulations, MITRE
        techniques, atomic tests) against the current phase, target OS and
        discovered services. Each decision becomes a ``run action: <command>``
        intent that ``Worker._steps_for`` runs verbatim. Already-queued
        actions are excluded so a command is proposed at most once.
        """
        try:
            from modules.selection.base import SelectionContext
            from modules.selection.registry import propose_next
        except Exception:
            return []
        target = (_host().resolve_target(self.task_id, self.store, self.graph) or "").strip()
        if not target:
            return []
        marker = self._ACTION_MARKER
        taken = {
            node.text[len(marker) :].strip()
            for node in self.graph.list("intent")
            if node.text.startswith(marker) and node.text[len(marker) :].strip()
        }
        goal = str((self.store.get(self.task_id) or {}).get("goal", "") or "")
        ctx = SelectionContext(
            target=target,
            phase=self._current_phase(),
            os_hint=self._os_hint(target),
            services=tuple(self._target_services(target)),
            has_creds=self._has_creds(),
            exclude=frozenset(taken),
            extra={"goal": goal},
        )
        decision = propose_next(ctx)
        if decision is None or not decision.command.strip():
            return []
        command = decision.command.strip()
        if command in taken:
            return []
        self._record_selector_decision(ctx, decision, command)
        self.activity.emit("planner", decision.source, f"action {command}: {decision.reason}")
        anchors = [asset.asset_id for asset in self.assets.list() if (asset.value or "").strip() == target][:1]
        queue_priority = decision.queue_priority if decision.queue_priority is not None else decision.priority
        return [(f"{marker}{command}", anchors, [], max(1, int(queue_priority)))]

    def _record_selector_decision(self, ctx, decision, command: str) -> None:
        """Append a deterministic selector choice to the decision ledger.

        A selector decision carries ``model_fallback=False`` and empty prompt
        and reply digests, so the ledger distinguishes evidence-based picks
        from LLM-planner picks at a glance. The context digest lets an operator
        confirm that an identical engagement state produced an identical
        action. Ledger failures never interrupt planning.

        Args:
            ctx: The ``SelectionContext`` the cascade scored.
            decision: The winning ``ActionDecision``.
            command: The committed command line.
        """
        try:
            from modules.loop import decision_log

            payload: dict = {}
            try:
                from core.config import load_payload

                payload = load_payload() or {}
            except Exception:
                payload = {}
            rec = decision_log.DecisionRecord(
                run_id=f"task:{self.task_id}",
                step=0,
                source=str(getattr(decision, "source", "selector")),
                model_fallback=False,
                chosen=command,
                reason=str(getattr(decision, "reason", ""))[:160],
                ctx_digest=decision_log.context_digest(ctx),
                config_digest=decision_log.config_digest(payload),
                candidates=(command,),
            )
            decision_log.record(rec)
        except Exception:
            return

    _OBJECTIVE_MARKER = "objective "
    _CONTINUATION_MARKER = "continuation: "

    def _continuation_candidates(self) -> list[tuple[str, list[int], list[int], int]]:
        """Turn the target's continuation record into planner candidates.

        Reads ``modules.lazy_continuation`` so the unfinished work a prior
        task on this target left behind (open serial steps, pending hints)
        wakes as ``continuation: <step>`` intents. Candidates whose text
        was already proposed in this graph are skipped, so one record is
        consumed once per task.
        """
        try:
            from modules import lazy_continuation
        except Exception:
            return []
        target = (_host().resolve_target(self.task_id, self.store, self.graph) or "").strip()
        if not target:
            return []
        already = {node.text for node in self.graph.list("intent") if node.text.startswith(self._CONTINUATION_MARKER)}
        anchors = [asset.asset_id for asset in self.assets.list() if (asset.value or "").strip() == target][:1]
        out: list[tuple[str, list[int], list[int], int]] = []
        for summary, _reason in lazy_continuation.recall_candidates(target, limit=3):
            if summary in already:
                continue
            out.append((summary, anchors, [], 7))
            self.activity.emit("planner", "continuation", f"recalled {summary[:160]}")
        return out

    def _objective_candidates(self) -> list[tuple[str, list[int], list[int], int]]:
        """Turn pending injected objectives into planner candidate intents.

        Reads the objective store through ``modules.lazy_objective_queue`` so
        objectives injected by the operator, Hermes/MCP or proven-outcome
        follow-ups become real work the planner admits. Each pending objective
        bound to this task's target (or globally scoped) becomes an
        ``objective <id>: <text>`` intent and is marked ``in_progress`` so one
        objective is claimed by a single round; the wrap-up settles it. Already
        tagged objectives are skipped so a pending item is proposed at most once.
        """
        try:
            from modules import lazy_objective_queue as _objq
        except Exception:
            return []
        target = (_host().resolve_target(self.task_id, self.store, self.graph) or "").strip()
        marker = self._OBJECTIVE_MARKER
        already = {
            _objq.objective_ids_from_text(node.text)
            for node in self.graph.list("intent")
            if node.text.startswith(marker)
        }
        already.discard("")
        try:
            candidates = _objq.pending_objectives(limit=2, target=target)
        except Exception:
            return []
        out: list[tuple[str, list[int], list[int], int]] = []
        anchors = [asset.asset_id for asset in self.assets.list() if (asset.value or "").strip() == target][:1]
        for candidate in candidates:
            if candidate.objective_id in already:
                continue
            summary = f"{marker}{candidate.objective_id}: {candidate.text}"
            out.append((summary, anchors, [], max(1, int(candidate.priority))))
            try:
                _objq.mark_started(candidate.objective_id, self.task_id)
            except Exception:
                pass
            self.activity.emit(
                "planner",
                "objective",
                f"claimed objective {candidate.objective_id} (priority {candidate.priority})",
            )
        return out

    @staticmethod
    def _has_creds() -> bool:
        """Return True when usable credentials are configured in the payload."""
        try:
            from core.config import load_payload

            payload = load_payload() or {}
            user = str(payload.get("start_user", "") or "").strip()
            secret = str(payload.get("start_pass", "") or payload.get("hash", "") or "").strip()
            return bool(user and secret)
        except Exception:
            return False

    def _pivot_prefix(self) -> str:
        """Return a proxychains prefix for the active pivot chain.

        Reads ``sessions/pivot_chain.json`` (written by ``autopivot``) and
        renders a dedicated proxychains config so lateral commands to
        internal hosts route through the last hop. Returns an empty string
        when no hop is active or the config cannot be written, so the
        proposal still runs directly instead of failing closed.
        """
        try:
            import shlex

            chain = json.loads((_host().SESSIONS_DIR / "pivot_chain.json").read_text(encoding="utf-8"))
            hops = chain.get("hops", []) or []
            if not hops:
                return ""
            port = int(hops[-1].get("port", 0) or 0)
            if port <= 0:
                return ""
            config = _host().SESSIONS_DIR / "pivot_proxychains.conf"
            body = (
                "strict_chain\nproxy_dns\ntcp_read_time_out 15000\n"
                f"tcp_connect_time_out 8000\n[ProxyList]\nsocks5 127.0.0.1 {port}\n"
            )
            if not config.is_file() or config.read_text(encoding="utf-8") != body:
                config.write_text(body, encoding="utf-8")
            return f"proxychains4 -q -f {shlex.quote(str(config))}"
        except Exception:
            return ""

    def _chain_credentials(self) -> list[dict]:
        """Return credential metadata rows for deterministic chain perception."""
        try:
            from modules.loop.context import LoopRuntime
            from modules.world_model import read_state_dict

            raw = read_state_dict(LoopRuntime.context().SESSIONS_DIR / "world_model.json") or {}
            rows = []
            for item in raw.get("credentials", []) or []:
                if not isinstance(item, dict):
                    continue
                rows.append(
                    {
                        "domain": item.get("domain", "") or item.get("host", ""),
                        "host": item.get("host", ""),
                        "username": item.get("username", "") or item.get("user", ""),
                    }
                )
            return rows
        except Exception:
            return []

    def _chain_candidates(self) -> list[tuple[str, list[int], list[int], int]]:
        """Turn deterministic unlocked chains into planner intent candidates."""
        try:
            from modules.loop import chain_perceptor
        except Exception:
            return []
        chains = chain_perceptor.perceive(self.graph, credentials=self._chain_credentials())
        if not chains:
            return []
        existing = {str(node.text or "").strip().lower() for node in self.graph.list("intent")}
        out: list[tuple[str, list[int], list[int], int]] = []
        assets_by_value: dict[str, int] = {}
        try:
            for node in self.assets.list():
                value = str(getattr(node, "value", "") or "").strip().lower()
                if value and value not in assets_by_value:
                    assets_by_value[value] = int(getattr(node, "asset_id", 0) or 0)
        except Exception:
            pass
        for chain in chains:
            summary = chain.next_action.strip()
            if not summary:
                continue
            if not summary.lower().startswith(("chain ", "run ", "test ")):
                summary = f"chain {summary}"
            if summary.lower() in existing:
                continue
            asset_ids = [assets_by_value[chain.host]] if chain.host in assets_by_value else []
            out.append((summary, asset_ids, list(chain.evidence_node_ids), int(chain.priority)))
        return out

    def _lateral_candidates(self) -> list[tuple[str, list[int], list[int], int]]:
        """Propose host-bound lateral movement from world-model evidence.

        Only runs once the primary target has a proven foothold, so lateral
        steps never queue before initial access. Every proposal is filtered
        through the same scope helper the worker uses and the host asset is
        inserted with the task id, so the asset gate has the final word.
        """
        try:
            from modules.loop.lateral_planner import plan_lateral
            from modules.world_model import read_state_dict
        except Exception:
            return []
        target = (_host().resolve_target(self.task_id, self.store, self.graph) or "").strip()
        if not target or not _host()._target_foothold_proven(target, self.task_id):
            return []
        try:
            raw = read_state_dict(_host().SESSIONS_DIR / "world_model.json") or {}
        except Exception:
            return []
        hosts = {ip: value for ip, value in (raw.get("hosts", {}) or {}).items() if str(ip).strip() != target}
        if not hosts:
            return []
        credentials = list(raw.get("credentials", []) or [])
        try:
            from core.config import load_payload

            payload = load_payload() or {}
            payload_user = str(payload.get("start_user", "") or "").strip()
            payload_secret = str(payload.get("start_pass", "") or payload.get("hash", "") or "").strip()
            if payload_user and payload_secret:
                credentials.append({"value": f"{payload_user}:{payload_secret}", "host": "", "service": ""})
        except Exception:
            pass
        marker = self._ACTION_MARKER
        taken = {
            node.text[len(marker) :].strip()
            for node in self.graph.list("intent")
            if node.text.startswith(marker) and node.text[len(marker) :].strip()
        }
        proposals = plan_lateral(
            hosts,
            credentials,
            pivot_prefix=self._pivot_prefix(),
            exclude=taken,
            limit=_host().MAX_LATERAL_INTENTS,
        )
        out: list[tuple[str, list[int], list[int], int]] = []

        def _insert_asset(ip: str):
            asset = next((a for a in self.assets.list("ip") if a.value == ip), None)
            if asset is None:
                try:
                    asset = self.assets.insert("ip", ip, task_id=self.task_id)
                except ValueError:
                    return None
            return asset

        for ip, value in sorted(hosts.items()):
            services = (value or {}).get("services", {}) or {}
            state = str((value or {}).get("state", "") or "")
            if services or state not in ("unscanned", "", "scanned", None):
                continue
            if f"lazynmap {ip}" in taken:
                continue
            allowed, reason = _host().scope_allows_target(self.task_id, self.store, ip)
            if not allowed:
                continue
            asset = _insert_asset(ip)
            if asset is None:
                continue
            out.append((f"{marker}lazynmap {ip}", [asset.asset_id], [], MAX_PRIORITY + 1))
            self.activity.emit("planner", "lateral-scan", f"side host {ip} has no world-model services; scanning")
            taken.add(f"lazynmap {ip}")
        for proposal in proposals:
            allowed, reason = _host().scope_allows_target(self.task_id, self.store, proposal.host)
            if not allowed:
                self.activity.emit("planner", "lateral-skip", f"{proposal.host}: {reason}")
                continue
            asset = _insert_asset(proposal.host)
            if asset is None:
                self.activity.emit("planner", "lateral-skip", f"{proposal.host}: asset rejected")
                continue
            out.append((f"{marker}{proposal.command}", [asset.asset_id], [], MAX_PRIORITY + 1))
            self.activity.emit(
                "planner",
                "lateral",
                f"{proposal.service} {proposal.host} via {proposal.credential_user or 'daemon'}",
            )
        return out

    def _initial_access_candidate(self, existing: set[str]) -> tuple[str, list[int], list[int], int] | None:
        """Guarantee one exploitation-class intent while no foothold exists.

        Winning a foothold is the loop's purpose, so this never depends on the
        operator goal wording. It emits one highest-priority ``gain initial
        access`` intent for any goal whose target has no proven foothold yet, so
        ``Worker._steps_for`` resolves ``auto_pwn <target>`` even when every
        model is unavailable. Once the host reaches ``exploited``/``owned`` the
        gate closes.

        Args:
            existing: Intent summaries already in the graph.

        Returns:
            The candidate tuple, or None when an access intent already exists,
            the target is unknown, a foothold is already proven, or the
            ``auto_pwn`` verb is unavailable.
        """
        if any(_host()._initial_access_intent(node.text.lower()) for node in self.graph.list("intent")):
            return None
        try:
            from modules.auto_registry import verb_enabled, verb_gap

            if verb_gap("auto_pwn") or not verb_enabled("auto_pwn"):
                return None
        except Exception:
            pass
        target = (_host().resolve_target(self.task_id, self.store, self.graph) or "").strip()
        if not target or _host()._target_foothold_proven(target, self.task_id):
            return None
        summary = f"gain initial access on {target}"
        if summary in existing:
            return None
        anchors = [a.asset_id for a in self.assets.list() if (a.value or "").strip() == target][:1]
        return summary, anchors, [], 10

    def _candidates(self) -> list[tuple[str, list[int], list[int], int]]:
        """Build candidate intents from serial todos, hints, coverage, findings."""
        out: list[tuple[str, list[int], list[int], int]] = []
        record = self.store.get(self.task_id) or {}
        scope = record.get("scope", []) or []
        attempted = self._attempted_family_map()
        try:
            from modules.reaction_bridge import load_reaction_triggers

            for reaction in load_reaction_triggers(self.task_id, consumer="planner"):
                text = str(reaction.get("text", ""))[:200]
                command = str(reaction.get("command", "") or "")
                family = _host().action_family(command or text)
                if family and family in attempted:
                    self.activity.emit(
                        "planner",
                        "dedupe",
                        f"dropped reaction for already-attempted family '{family}': {text[:100]}",
                    )
                    continue
                if text:
                    out.append((text, [], [], 1))
        except Exception:
            pass
        step = self.todos.next_pending()
        if step:
            satisfied = any(
                step["text"][:30].lower() in n.text.lower() for n in self.graph.list("fact") if n.state == "done"
            )
            if satisfied:
                self.todos.complete(int(step["id"]))
                step = self.todos.next_pending()
            if step:
                facts = [n.node_id for n in self.graph.list("fact") if n.state == "done"][-3:]
                scoped = [a.asset_id for a in self.assets.untested_for(self.graph, scope, limit=2)]
                out.append((f"advance serial chain: {step['text']}", scoped, facts, 9))
                return out
        for hint in self.graph.list("hint", "pending"):
            out.append((f"steered probe: {hint.text}", self.graph.anchors_for(hint.node_id), [], 8))
            self.graph.set_state(hint.node_id, "done")
        try:
            from modules.scan_brief import brief_path_for, focus_summary, intents_from_brief, load_brief

            brief = load_brief(brief_path_for(_host().resolve_target(self.task_id, self.store, self.graph)))
            if brief:
                wanted_intents = {n.text for n in self.graph.list("intent")}
                target_value = str(brief.get("target", "") or "")
                asset_ids = []
                for asset in self.assets.list():
                    if asset.value == target_value:
                        asset_ids = [asset.asset_id]
                        break
                for text in intents_from_brief(brief):
                    if text in wanted_intents:
                        continue
                    out.append((text, asset_ids, [], 7))
                    wanted_intents.add(text)
                self.activity.emit(
                    "planner",
                    "brief",
                    f"scan brief loaded: {focus_summary(brief)}",
                )
        except Exception:
            pass
        from modules.loop.candidate_provider import default_providers

        for provider in default_providers():
            out.extend(provider.collect(self))
        try:
            from modules.loop.planner_bridge import bridge_candidates_for_task

            proposed_now = {summary for summary, _a, _p, _r in out}
            target = _host().resolve_target(self.task_id, self.store, self.graph)
            if target:
                for summary, anchors, priority in bridge_candidates_for_task(target, proposed_now):
                    out.append((summary, anchors, [], priority))
        except Exception:
            pass
        for asset in self.assets.untested_for(self.graph, scope, limit=_host().MAX_INTENTS_PER_ROUND):
            out.append((f"probe {asset.kind} {asset.value}", [asset.asset_id], [], 6))
        proposed = {summary for summary, _a, _p, _r in out}
        try:
            from modules.lazy_installer import installer_enabled as _installer_on
            from modules.lazy_installer import intent_for as _installer_intent

            if _installer_on():
                wanted = {n.text for n in self.graph.list("intent")}
                for fact in self.graph.list("fact"):
                    gap = str((fact.meta or {}).get("capability_gap", "") or "")
                    if not gap:
                        continue
                    try:
                        from modules.auto_registry import binary_available as _binary_ok

                        if _binary_ok(gap):
                            continue
                    except Exception:
                        pass
                    summary = _installer_intent(gap)
                    if summary and summary not in wanted and summary not in proposed:
                        out.append((summary, [], [], 7))
                        proposed.add(summary)
        except Exception:
            pass
        try:
            scores = _host().load_intel_scores()
        except Exception:
            scores = {}
        if scores:
            boosted = []
            for summary, asset_ids, parents, priority in out:
                bonus = 0
                for asset_id in asset_ids:
                    asset = self.assets.get(asset_id)
                    if asset is not None and asset.value in scores:
                        bonus = max(bonus, min(4, int(scores[asset.value] / 10)))
                boosted.append(
                    (
                        summary,
                        asset_ids,
                        parents,
                        priority if priority > MAX_PRIORITY else min(10, priority + bonus),
                    )
                )
            out = boosted
            self.activity.emit("planner", "intel", f"exposure-ranked {len(out)} candidates from intel_summary")
        try:
            from modules.lazy_world_diff import recent_changes as _recent_changes

            asset_ids_by_value = {asset.value: asset.asset_id for asset in self.assets.list()}
            change_seen: set[str] = set()
            for row in _recent_changes(_host().SESSIONS_DIR, days=7)[: _host().MAX_CHANGE_INTENTS]:
                value = str(row.get("ip", ""))
                if not value or value in change_seen:
                    continue
                change_seen.add(value)
                detail = row.get("after") or row.get("before") or {}
                what = str(detail.get("service") or detail.get("os") or row.get("port") or "")
                summary = f"re-test {value} after {row.get('kind', 'change')}" + (f" ({what})" if what else "")
                if summary in proposed:
                    continue
                proposed.add(summary)
                out.append((summary, [asset_ids_by_value[value]] if value in asset_ids_by_value else [], [], 8))
            self.activity.emit("planner", "diff", "change-driven re-test intents queued")
        except Exception:
            pass
        try:
            from modules.lazy_world_diff import load_ghosts as _load_ghosts

            ghost_seen: set[str] = set()
            ghost_rows = [
                (host, record)
                for host, record in (_load_ghosts(_host().SESSIONS_DIR).get("hosts", {}) or {}).items()
                if record.get("state") == "ghost"
            ]
            for host, record in ghost_rows[: _host().MAX_GHOST_INTENTS]:
                if host in ghost_seen:
                    continue
                ghost_seen.add(host)
                answers = ", ".join(str(a) for a in (record.get("answers", []) or [])[:3])
                summary = f"verify ghost host {host}" + (f" still answering {answers}" if answers else "")
                if summary in proposed:
                    continue
                proposed.add(summary)
                value = host if host in asset_ids_by_value else ""
                out.append((summary, [asset_ids_by_value[value]] if value else [], [], 7))
            if ghost_rows:
                self.activity.emit("planner", "diff", f"{len(ghost_rows)} ghost hosts queued for verification")
        except Exception:
            pass
        for finding in self.graph.list("finding")[-2:]:
            out.append(
                (f"extend finding: {finding.text[:120]}", self.graph.anchors_for(finding.node_id), [finding.node_id], 7)
            )
        heat: dict[int, int] = {}
        for node in self.graph.list("intent"):
            if node.state in EXPLORATION_ACTIVE_STATES:
                for asset_id in self.graph.anchors_for(node.node_id):
                    heat[asset_id] = heat.get(asset_id, 0) + 2
        for node in self.graph.list("finding"):
            for asset_id in self.graph.anchors_for(node.node_id):
                heat[asset_id] = heat.get(asset_id, 0) + 3
        if heat:
            ranked = []
            for summary, asset_ids, parents, priority in out:
                bonus = 0
                for asset_id in asset_ids:
                    bonus = max(bonus, min(3, heat.get(int(asset_id), 0)))
                ranked.append(
                    (
                        summary,
                        asset_ids,
                        parents,
                        priority if priority > MAX_PRIORITY else min(10, priority + bonus),
                    )
                )
            ranked.sort(key=lambda row: (-max([heat.get(int(a), 0) for a in row[1]] or [0]), -row[3]))
            out = ranked
            self.activity.emit("planner", "force", f"force-ranked {len(out)} candidates by graph heat")
        if not out and not self.graph.list("intent"):
            target = _host().resolve_target(self.task_id, self.store, self.graph)
            out.append((f"baseline recon: enumerate {target or 'target surface'}", [], [], DEFAULT_PRIORITY))
        try:
            from modules.auto_registry import propose_intents as _auto_intents
            from modules.finding_lifecycle import suppressed_values as _suppressed

            goal_text = str(record.get("goal", "") or "")
            auto_target = _host().resolve_target(self.task_id, self.store, self.graph) or ""
            try:
                suppressed = set(_suppressed())
            except Exception:
                suppressed = set()
            if not any(val and val in auto_target for val in suppressed):
                finding_texts = tuple(
                    n.text
                    for n in self.graph.list("finding")[-4:]
                    if not any(val and val in n.text for val in suppressed)
                )
                for summary in _auto_intents(goal_text, auto_target, finding_texts):
                    out.append((summary, [], [], 7))
        except Exception:
            pass
        try:
            from modules.auto_registry import propose_addon_intents as _addon_intents

            auto_target = _host().resolve_target(self.task_id, self.store, self.graph) or ""
            services = [n.value for n in self.assets.list("service")]
            known = {summary for summary, _a, _p, _pr in out}
            for summary in _addon_intents(services, auto_target):
                if summary in known or self._ledger_fresh_summary(summary):
                    if summary not in known:
                        known.add(summary)
                    continue
                out.append((summary, [], [], 6))
                known.add(summary)
        except Exception:
            pass
        try:
            from modules.custom_tools import match_tools as _custom_matches

            auto_target = _host().resolve_target(self.task_id, self.store, self.graph) or ""
            known = {summary for summary, _a, _p, _pr in out}
            service_text = " ".join(n.value for n in self.assets.list("service"))
            for tool in _custom_matches(f"{record.get('goal', '')} {auto_target} {service_text}"):
                summary = f"custom tool {tool['name']} {auto_target}".strip()
                if summary not in known:
                    out.append((summary, [], [], 6))
                    known.add(summary)
        except Exception as exc:
            _host()._LOG.debug("custom-tool proposals skipped: %s", exc)
        try:
            from modules.auto_registry import ADDON_TRIGGER_CAP
            from modules.module_registry import ModuleRegistry

            auto_target = _host().resolve_target(self.task_id, self.store, self.graph) or ""
            corpus = [str(record.get("goal", "") or "")]
            corpus.extend(n.text for n in self.graph.list("finding")[-4:])
            corpus.extend(n.value for n in self.assets.list("service"))
            known = {summary for summary, _a, _p, _pr in out}
            for summary in ModuleRegistry.get_instance().proposal_intents(
                corpus, target=auto_target, limit=ADDON_TRIGGER_CAP
            ):
                if summary in known or self._ledger_fresh_summary(summary):
                    if summary not in known:
                        known.add(summary)
                    continue
                out.append((summary, [], [], 4))
                known.add(summary)
        except Exception as exc:
            _host()._LOG.debug("module-registry proposals skipped: %s", exc)
        try:
            policy = _host()._lazy_policy()

            if policy is not None:
                auto_target = _host().resolve_target(self.task_id, self.store, self.graph) or ""
                if auto_target:
                    known = {summary for summary, _a, _p, _pr in out}
                    for summary in _host()._policy_proposals(policy, auto_target):
                        if summary not in known:
                            out.append((summary, [], [], 3))
                            known.add(summary)
        except Exception as exc:
            _host()._LOG.debug("policy proposals skipped: %s", exc)
        return self._rl_rank(out)

    def _detection_penalties(self, out: list[tuple[str, list[int], list[int], int]]) -> dict[str, int]:
        """Demote candidates once the round's detection budget is spent.

        The budget is opt-in (``orchestrator.limits.detection_budget``,
        zero by default). Candidates are walked in their existing order
        (the graph-heat invariant) and each summary is assessed by the
        oracle and charged; once the cumulative charge exceeds the budget,
        that candidate and every later one lose one priority level, or two
        when their own probability is high. The oracle category is the
        generic ``execution`` bucket because a candidate summary carries no
        kill-chain phase.

        Error contract: a failing oracle never breaks ranking. The
        candidate is charged zero and the failure is logged, because this
        is an advisory demotion, not the execution gate.

        Args:
            out: Candidate tuples ``(summary, asset_ids, parents, priority)``.

        Returns:
            Mapping of summary to a non-positive priority delta.
        """
        try:
            from modules import orchestrator_config as _detection_config

            settings = _detection_config.limits()
            if not isinstance(settings, dict):
                settings = {}
            budget_value = float(settings.get("detection_budget", 0.0) or 0.0)
        except (ImportError, TypeError, ValueError):
            return {}
        if budget_value <= 0:
            return {}
        try:
            from modules.loop_ai_bridge import annotate_detection
            from modules.loop_guardrails import DetectionPressureBudget
        except ImportError:
            return {}
        budget = DetectionPressureBudget(budget_value)
        penalties: dict[str, int] = {}
        for summary, *_rest in out:
            try:
                assessment = annotate_detection(summary, "execution") or {}
                probability = float(assessment.get("probability", 0.0) or 0.0)
            except (TypeError, ValueError, AttributeError) as exc:
                _host()._LOG.warning("detection assessment failed for %s: %s", summary[:60], exc)
                probability = 0.0
            except Exception as exc:
                _host()._LOG.warning("detection oracle unavailable for %s: %s", summary[:60], exc)
                probability = 0.0
            budget.charge(probability)
            if budget.over():
                penalties[summary] = (
                    _host().DETECTION_DEMOTE_HIGH
                    if probability >= _host().DETECTION_HIGH_PRIOR
                    else _host().DETECTION_DEMOTE
                )
        return penalties

    def _rl_rank(self, out: list[tuple[str, list[int], list[int], int]]) -> list[tuple[str, list[int], list[int], int]]:
        """Re-weight candidate priorities by learned decision-quality yield.

        Closes the decision-quality reward loop: each candidate's tool
        class carries a Q-value learned from whether that class produced
        intel earlier in the engagement. Classes that kept producing are
        nudged up, classes that stopped are demoted, and unseen or neutral
        classes are left at their base priority. Only the priority is
        touched, never the list order, so the graph-heat ordering invariant
        the frontier and the force-rank test rely on is preserved; the
        frontier then claims higher-priority intents first.

        Args:
            out: Candidate tuples ``(summary, asset_ids, parents, priority)``.

        Returns:
            The candidates with RL-adjusted priorities, in the same order.
        """
        if not out:
            return out
        _telemetry = _host().mediation_telemetry()
        try:
            yields = _telemetry.tool_class_yields([row[0] for row in out]) if _telemetry is not None else {}
        except Exception:
            yields = {}
        pressure = self._detection_penalties(out)
        if not yields and not pressure:
            return out
        adjusted: list[tuple[str, list[int], list[int], int]] = []
        demoted = 0
        boosted = 0
        for summary, asset_ids, parents, priority in out:
            quality = yields.get(summary)
            delta = pressure.get(summary, 0)
            if quality is not None:
                if quality >= _host().RL_YIELD_BOOST_STRONG:
                    delta += 2
                elif quality >= _host().RL_YIELD_BOOST_WEAK:
                    delta += 1
                elif quality <= _host().RL_YIELD_DEMOTE_STRONG:
                    delta -= 2
                elif quality <= _host().RL_YIELD_DEMOTE_WEAK:
                    delta -= 1
            if delta > 0:
                boosted += 1
            elif delta < 0:
                demoted += 1
            adjusted.append(
                (
                    summary,
                    asset_ids,
                    parents,
                    priority if priority > MAX_PRIORITY else max(1, min(MAX_PRIORITY, priority + delta)),
                )
            )
        if boosted or demoted:
            self.activity.emit(
                "planner",
                "rl",
                f"decision-quality re-rank: boosted {boosted}, demoted {demoted} of {len(adjusted)} candidates",
            )
        return adjusted

    def finalize(self, reason: str = "task ending") -> dict:
        """Final planner round: park open intents and record the wrap-up.

        Port of the timeout wrap-up round: nothing new is dispatched,
        every open/pending/running intent is parked as stopped so the
        frontier is clean, and the reason lands in the activity stream
        for the audit trail.
        """
        stopped = 0
        for node in self.graph.list("intent"):
            if node.state in ("open", "pending", "running"):
                self.graph.set_state(node.node_id, "stopped")
                stopped += 1
        self.activity.emit("planner", "final-round", f"final planner round ({reason}); parked {stopped} open intent(s)")
        return {"stopped": stopped, "reason": reason}

    def _delta_sink(self):
        """Return a throttled delta reporter for the planner activity log.

        Returns:
            Callable ``on_delta`` sink that forwards the real streamed
            text with a ``flush`` method the pool calls at completion.
        """
        from modules.loop.model_stream import ModelDeltaSink

        return ModelDeltaSink(lambda text: self.activity.emit("planner", "stream", text))

    def _llm_candidates(self, existing: set[str]) -> list[tuple[str, list[int], list[int], int]]:
        """Ask the configured LLM chain for extra intents; empty without members."""
        try:
            from modules.harness import gate as _harness_gate

            if not _harness_gate("plan_llm"):
                return []
        except Exception:
            pass
        try:
            from modules.lazy_loop import LlmPool as _Pool

            pool = _Pool()
            chain = _host().task_llm_chain(self.store, self.task_id)
            if not pool.members() and not chain:
                return []
            record = self.store.get(self.task_id) or {}
            context = _host().build_prompt_context(
                self.task_id, self.graph, self.assets, self.store, budget=pool.context_budget()
            )
            try:
                from modules.lazy_hebb import last_recall

                stats = last_recall()
                if stats.get("count"):
                    self.activity.emit(
                        "planner",
                        "hebb",
                        f"hebb intel: {stats['count']} memories"
                        f" ({stats['hops']} propagated) recalled in {stats['ms']}ms",
                    )
            except Exception:
                pass
            prompt = (
                f"Goal: {(record.get('goal', ''))[:300]}\n{context}\n"
                f"{self._passive_block}\n{self._chains_block}\n"
                f"Constraints: {_host().constraint_block(record.get('constraints', []), scope='planner')[:400]}\n"
                "Propose up to 3 next probe intents, one per line, no bullets."
            )
            reply = ""
            try:
                _ai = _host().mediation_telemetry()

                if _ai is not None and _ai.swan_available():
                    reply = _ai.swan_consult(prompt, task_type="recon", phase="enumeration", timeout=600.0)
                    if reply:
                        self.activity.emit("planner", "swan", "SWAN ensemble produced the planning reply")
            except Exception:
                reply = ""
            if not reply:
                reply = (
                    pool.complete(
                        prompt,
                        max_tokens=400,
                        members=chain or None,
                        task_id=self.task_id,
                        on_delta=self._delta_sink(),
                    )
                    or ""
                )
        except Exception:
            return []
        out: list[tuple[str, list[int], list[int], int]] = []
        for line in reply.splitlines():
            summary = re.sub(r"^[\d\-\*\.\#\)\s]+", "", line).strip()[:200]
            if len(summary) < 8 or summary in existing:
                continue
            if _host().reject_llm_candidate(summary):
                continue
            if self._denied(summary):
                continue
            out.append((summary, [], [], 6))
            if len(out) >= 2:
                break
        if out:
            try:
                self.activity.emit("planner", "llm", f"LLM proposed {len(out)} intents")
            except Exception:
                pass
        return out

    def _stall_intent(self, existing: set[str]) -> tuple[str, list[int], list[int], int] | None:
        """Force one forward intent when exploration stalled like the planner.

        Fires only when goals are unmet and no intent is open/running.
        Prefers an untested scoped asset, else re-drives the most recent
        done intent with a new mechanism, else a scoped baseline probe.
        """
        record = self.store.get(self.task_id) or {}
        scope = record.get("scope", []) or []
        for asset in self.assets.untested_for(self.graph, scope, limit=4):
            summary = f"probe {asset.kind} {asset.value}"
            if summary not in existing:
                return summary, [asset.asset_id], [], 6
        done = [n for n in self.graph.list("intent") if n.state == "done"]
        if done:
            last = done[-1]
            summary = f"re-drive with new mechanism: {last.text[:120]}"
            if summary not in existing:
                return summary, self.graph.anchors_for(last.node_id), [last.node_id], 6
        target = _host().resolve_target(self.task_id, self.store, self.graph) or "target"
        summary = f"baseline recon: enumerate {target}"
        if summary not in existing:
            return summary, [], [], DEFAULT_PRIORITY
        return None
