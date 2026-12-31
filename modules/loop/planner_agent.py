"""Planner contract helpers: intent normalisation, dedupe, and proof checks.

The planner's tool handlers live with the planner object because they close over
its graph, assets, store and activity log. The rules they enforce are pure and
live here so the server-side contract is testable without a running agent.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable

from modules.loop.vocabulary import MAX_PRIORITY

MAX_BATCH = 4


def normalize_intent(text: str) -> str:
    """Return the comparison form of an intent summary.

    Args:
        text: Raw intent summary.

    Returns:
        Lowercase, alphanumeric-only text.
    """
    from modules.loop.intent_text import normalize_intent as _normalize

    return _normalize(text)


def intent_signature(text: str, asset_ids: Iterable[int] = (), parent_ids: Iterable[int] = ()) -> tuple:
    """Return the dedupe key for an intent.

    Args:
        text: Intent summary.
        asset_ids: Target asset ids.
        parent_ids: Upstream fact/finding ids.

    Returns:
        ``(normalised text, sorted assets, sorted parents)``.
    """
    return (
        normalize_intent(text),
        tuple(sorted(int(value) for value in asset_ids)),
        tuple(sorted(int(value) for value in parent_ids)),
    )


TODO_MARKS = {"pending": "☐", "in_progress": "▶", "done": "✔"}
TODO_PROMPT_LIMIT = 12
TODO_ADVANCE_GUIDANCE = (
    "Advance accordingly: dispatch intents only for next steps whose prerequisite steps are "
    "completed or whose depended-on facts exist; update the list with todo_write (mark steps "
    "already satisfied by facts as completed). Do not re-dispatch steps already pending or "
    "in_progress on the list."
)


def render_todos(items: list, limit: int = TODO_PROMPT_LIMIT) -> str:
    """Render persisted planning todos for the wake prompt.

    Args:
        items: Todo mappings with ``text`` and ``state``.
        limit: Maximum rows rendered.

    Returns:
        Marked rows plus the advance guidance, or ``(empty)``.
    """
    lines = [
        f"  {TODO_MARKS.get(str(item.get('state', 'pending')), '☐')} {str(item.get('text', ''))[:140]}"
        for item in (items or [])[:limit]
    ]
    if not lines:
        return "(empty)"
    return "\n".join(lines) + "\n" + TODO_ADVANCE_GUIDANCE


def is_duplicate(existing: Iterable[object], text: str, asset_ids=(), parent_ids=()) -> bool:
    """Return whether an intent with the same summary, assets and lineage exists.

    Args:
        existing: Iterable of objects with ``text`` and optional ``meta``.
        text: Candidate summary.
        asset_ids: Candidate target assets.
        parent_ids: Candidate upstream nodes.

    Returns:
        True when an existing intent has the identical signature.
    """
    candidate = intent_signature(text, asset_ids, parent_ids)
    for node in existing:
        meta = getattr(node, "meta", {}) or {}
        if (
            intent_signature(
                str(getattr(node, "text", "")),
                meta.get("asset_ids", []),
                meta.get("parent_ids", []),
            )
            == candidate
        ):
            return True
    return False


def valid_asset_ids(assets, raw: Iterable[object]) -> list[int]:
    """Filter asset ids to ids that exist in the asset graph.

    Args:
        assets: Asset graph with ``get(id)``.
        raw: Candidate ids from the model.

    Returns:
        Unique existing ids, preserving input order.
    """
    out: list[int] = []
    for value in raw or []:
        try:
            asset_id = int(value)
        except (TypeError, ValueError):
            continue
        if asset_id in out:
            continue
        try:
            if assets.get(asset_id) is not None:
                out.append(asset_id)
        except Exception:
            continue
    return out


def valid_parent_ids(graph, raw: Iterable[object]) -> list[int]:
    """Filter parent ids to existing fact/finding nodes.

    Args:
        graph: Exploration graph with ``get(id)``.
        raw: Candidate ids from the model.

    Returns:
        Unique existing fact/finding ids, preserving input order.
    """
    out: list[int] = []
    for value in raw or []:
        try:
            node_id = int(value)
        except (TypeError, ValueError):
            continue
        if node_id in out:
            continue
        node = graph.get(node_id)
        if node is not None and getattr(node, "kind", "") in ("fact", "finding"):
            out.append(node_id)
    return out


def quantitative_shortfall(goal_text: str, findings: int, coverage_pct: float | None) -> str:
    """Return why a measurable goal cannot be proven yet.

    Args:
        goal_text: Goal sentence.
        findings: Current finding count.
        coverage_pct: Current coverage percentage, or ``None`` when unknown.

    Returns:
        A rejection reason, or an empty string when the goal is provable.
    """
    flags = re.search(r"(\d+)\s*(?:flags?|findings?|vulnerabilities)", goal_text, re.IGNORECASE)
    if flags and int(findings or 0) < int(flags.group(1)):
        return f"goal requires {flags.group(1)} findings but the graph has {findings}; keep dispatching work"
    percent = re.search(r"(\d+)\s*%", goal_text)
    if percent and coverage_pct is not None and coverage_pct < int(percent.group(1)):
        return f"goal requires coverage {percent.group(1)}% but current coverage is {coverage_pct}%"
    return ""


def build_toolset(planner, created: list, existing: set[str]) -> dict:
    """Bind planner tools to a planner task graph.

    Args:
        planner: Planner instance owning graph, assets, store and activity.
        created: List collecting newly queued intent nodes.
        existing: Set of already queued summary strings.

    Returns:
        Tool-name to callable mapping for the planner agent.
    """
    from modules import lazy_loop as _core
    from modules.loop.vocabulary import MAX_PRIORITY

    _loop_fact_gate = _core._loop_fact_gate
    _foothold_dependent_intent = _core._foothold_dependent_intent
    resolve_target = _core.resolve_target
    _target_foothold_proven = _core._target_foothold_proven

    def graph_overview() -> str:
        """Return the current graph overview as JSON."""
        import json as _json

        return _json.dumps(planner.graph.overview(), default=str)[:3500]

    def list_facts(query: str = "", limit: int = 20) -> str:
        """Return recent facts, optionally keyword-filtered."""
        return "\n".join(
            node.text[:220] for node in planner.graph.list_facts(query, limit=max(1, min(50, int(limit or 20))))
        )

    def list_findings(limit: int = 10) -> str:
        """Return findings with severity and status."""
        rows = []
        for node in planner.graph.list("finding")[-max(1, min(30, int(limit or 10))) :]:
            meta = node.meta or {}
            rows.append(f"#{node.node_id} [{meta.get('severity', '')}/{meta.get('status', '')}] {node.text[:220]}")
        return "\n".join(rows) or "(none)"

    def list_assets(kind: str = "", limit: int = 20) -> str:
        """Return scoped assets of the engagement."""
        scope = (planner.store.get(planner.task_id) or {}).get("scope", []) or []
        rows = [
            f"{asset.kind}:{asset.value[:120]}"
            for asset in planner.assets.scoped(scope, kind or "")[: max(1, min(60, int(limit or 20)))]
        ]
        return "\n".join(rows) or "(none)"

    def list_goals() -> str:
        """Return the goal tree with state."""
        return (
            "\n".join(f"#{goal.node_id} [{goal.state}] {goal.text[:200]}" for goal in planner.graph.list("goal"))
            or "(none)"
        )

    def node_detail(node_id: int = 0) -> str:
        """Return one node with its anchors and edges."""
        import json as _json

        return _json.dumps(planner.graph.node_detail(int(node_id)), default=str)[:3000]

    def _valid_assets(raw) -> list[int]:
        return valid_asset_ids(planner.assets, raw)

    def _valid_parents(raw) -> list[int]:
        return valid_parent_ids(planner.graph, raw)

    def _intent_signature(text: str, asset_ids, parent_ids) -> tuple:
        return intent_signature(text, asset_ids, parent_ids)

    def _queue_intent(
        summary: str,
        priority: int = 6,
        asset_ids=None,
        parent_ids=None,
        hypothesis_id: int = 0,
        new_evidence: str = "",
        reopen_reason: str = "",
        requires=None,
        effects=None,
    ) -> tuple[int, str]:
        text = str(summary or "").strip()[:300]
        if not text:
            return 0, "rejected: empty intent"
        if text.lower().startswith("run action:"):
            return 0, (
                "rejected: an intent is an exploration direction, not a command; describe what to "
                "explore/verify/exploit and let the worker choose the tool"
            )
        aids = _valid_assets(asset_ids)
        pids = _valid_parents(parent_ids)
        signature = _intent_signature(text, aids, pids)
        intents = planner.graph.list("intent")
        for node in intents:
            meta = node.meta or {}
            if _intent_signature(node.text, meta.get("asset_ids", []), meta.get("parent_ids", [])) == signature:
                return 0, "rejected: duplicate intent (same summary, assets and lineage)"
        from modules.loop.duplicate_intent import find_duplicate

        duplicate = find_duplicate(text, aids, pids, intents) if (aids or not pids) else None
        if duplicate is not None:
            planner.activity.emit(
                "planner",
                "dedupe",
                f"rejected near-duplicate of in-flight intent #{duplicate.node_id}: {text[:120]}",
                intent_id=duplicate.node_id,
            )
            return (
                0,
                f"rejected: duplicates in-flight intent #{duplicate.node_id} ({duplicate.text[:120]}); "
                f"extend intent #{duplicate.node_id} with steer_work instead of dispatching a near-duplicate",
            )
        from modules.loop import hypotheses

        hypothesis_error = hypotheses.guard_intent(
            planner.graph,
            text,
            hypothesis_id=int(hypothesis_id or 0),
            new_evidence=str(new_evidence or ""),
            reopen_reason=str(reopen_reason or ""),
        )
        if hypothesis_error:
            return 0, hypothesis_error
        from modules.loop import discovery_gate

        if discovery_gate.enabled():
            covered, refusal = discovery_gate.check(planner.graph, text)
            if not covered:
                return 0, refusal
        denied = planner._denied(text)
        if denied:
            return 0, f"blocked by constraint: {denied}"
        if _loop_fact_gate() and _foothold_dependent_intent(text):
            target = resolve_target(planner.task_id, planner.store, planner.graph)
            if target and not _target_foothold_proven(target, planner.task_id):
                return 0, "deferred: waiting for a foothold"
        try:
            from modules.loop import credit as _credit
            from modules.loop import plan_contract

            contract_error = plan_contract.gate_intent(
                planner,
                _credit.snapshot_world(),
                text,
                requires,
                priority,
            )
            if contract_error:
                return 0, contract_error
        except Exception:
            pass
        meta = {"asset_ids": aids, "parent_ids": pids}
        if requires:
            meta["requires"] = requires if isinstance(requires, list) else [requires]
        if effects:
            meta["effects"] = effects if isinstance(effects, list) else [effects]
        try:
            node = planner.graph.add_node(
                "intent",
                text,
                priority=max(1, min(MAX_PRIORITY, int(priority or 6))),
                meta=meta,
            )
        except Exception as exc:
            return 0, f"error: {exc}"
        origin = planner._origin_fact()
        if origin:
            planner.graph.add_edge(origin, node.node_id, "spawns")
        for parent_id in pids:
            planner.graph.add_edge(parent_id, node.node_id, "derived_from")
        for asset_id in aids:
            try:
                planner.graph.anchor(node.node_id, asset_id)
            except Exception:
                continue
        existing.add(text)
        created.append(node)
        planner.activity.emit("planner", "intent", f"#{node.node_id} {text}", intent_id=node.node_id)
        return node.node_id, ""

    def add_intent(
        summary: str = "",
        priority: int = 6,
        asset_ids=None,
        intents=None,
        parent_ids=None,
        hypothesis_id: int = 0,
        new_evidence: str = "",
        reopen_reason: str = "",
        requires=None,
        effects=None,
    ) -> str:
        """Queue one or more exploration directions, at most four per batch."""
        import json as _json

        batch = isinstance(intents, list) and bool(intents)
        items = (
            intents
            if batch
            else [
                {
                    "summary": summary,
                    "priority": priority,
                    "asset_ids": asset_ids,
                    "parent_ids": parent_ids,
                    "requires": requires,
                    "effects": effects,
                }
            ]
        )
        if batch and len(items) > 4:
            return "rejected: batch limit is 4 intents"
        ids: list[int] = []
        errors: dict[str, str] = {}
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                errors[str(index)] = "rejected: intent must be an object"
                ids.append(0)
                continue
            node_id, error = _queue_intent(
                str(item.get("summary", "") or ""),
                int(item.get("priority", priority) or 6),
                item.get("asset_ids", asset_ids),
                item.get("parent_ids", parent_ids),
                int(item.get("hypothesis_id", hypothesis_id) or 0),
                str(item.get("new_evidence", new_evidence) or ""),
                str(item.get("reopen_reason", reopen_reason) or ""),
                item.get("requires", requires),
                item.get("effects", effects),
            )
            ids.append(node_id)
            if error:
                errors[str(index)] = error
        if not batch:
            if errors.get("0"):
                return errors["0"]
            return f"intent #{ids[0]} queued"
        payload = {"ids": ids}
        if errors:
            payload["errors"] = errors
        return _json.dumps(payload)

    def todo_read() -> str:
        """Return the shared todolist persisted across planner wakes."""
        import json as _json

        return _json.dumps(planner.todos.as_list())[:3000]

    def todo_write(items=None) -> str:
        """Replace the shared todolist with the planner's serial chain."""
        if not isinstance(items, list):
            return "rejected: items must be a list"
        stored = planner.todos.replace(items)
        planner.activity.emit("planner", "todo", f"todolist updated ({len(stored)} step(s))")
        return f"todolist persisted: {len(stored)} step(s)"

    def report_planning_wait(
        reason: str = "", prerequisite: str = "", prerequisite_ids=None, revisit_condition: str = ""
    ) -> str:
        """Record why the planner is waiting on existing prerequisites."""
        from modules.loop import planning_wait

        refusal = planning_wait.validate(planner.graph, prerequisite_ids, reason, revisit_condition)
        if refusal:
            return refusal
        body = f"waiting: {str(reason or '').strip()[:200]}"
        if prerequisite:
            body += f"; prerequisite: {str(prerequisite).strip()[:160]}"
        validated: list[int] = []
        for raw_id in prerequisite_ids or []:
            node_id = int(raw_id)
            if node_id not in validated:
                validated.append(node_id)
        body += "; prerequisites: " + ", ".join(f"#{node_id}" for node_id in validated[:16])
        body += f"; revisit: {str(revisit_condition).strip()[:160]}"
        wake = planning_wait.next_wake(planner.graph, prerequisite_ids)
        if wake:
            body += f"; next check: {wake}"
        node = planner.graph.add_node("hint", body[:300], state="pending", meta={"source": "planning_wait"})
        planner._planning_wait = body[:300]
        planner.activity.emit("planner", "wait", body[:300], intent_id=node.node_id)
        return f"wait #{node.node_id} recorded"

    def list_worker_traces(q: str = "", limit: int = 50) -> str:
        """List executed intents that have a trace, with state and summary."""
        import json as _json

        from modules.loop import traces

        return _json.dumps(traces.executed_works(planner.graph, q=q, limit=limit), ensure_ascii=False)[:3000]

    def get_worker_trace(intent_id: int = 0, q: str = "", step_ids=None, limit: int = 50) -> str:
        """Return one intent's step flow, a keyword filter, or full step details."""
        import json as _json

        from modules.loop import traces

        try:
            payload = traces.trace_view(planner.activity, intent_id, q=q, step_ids=step_ids, limit=limit)
        except (KeyError, ValueError) as exc:
            return f"rejected: {exc}"
        return _json.dumps(payload, default=str)[:4000]

    def search_all_worker_traces(query: str = "", limit: int = 20) -> str:
        """Search every worker trace in this task for a keyword."""
        import json as _json

        from modules.loop import traces

        cap = max(1, min(50, int(limit or 20)))
        hits = traces.compact_hits(planner.activity.search_all(str(query or ""), limit=cap), cap)
        return _json.dumps(hits) if hits else "no hits"

    def list_untested_assets(kind: str = "", limit: int = 20) -> str:
        """List scoped assets no worker has tested yet."""
        scope = (planner.store.get(planner.task_id) or {}).get("scope", []) or []
        allowed = {(item.get("kind"), item.get("value")) for item in scope if item.get("value")}
        rows = []
        for asset in planner.assets.list(kind or ""):
            if asset.tested:
                continue
            if allowed and (asset.kind, asset.value) not in allowed:
                continue
            rows.append(f"#{asset.asset_id} {asset.kind}:{asset.value[:120]}")
            if len(rows) >= max(1, min(80, int(limit or 20))):
                break
        return "\n".join(rows) or "(none)"

    def add_task_scope(kind: str = "", value: str = "", reason: str = "") -> str:
        """Register one explicitly authorized scope item."""
        body = str(value or "").strip()
        if not body:
            return "rejected: empty scope value"
        try:
            planner.store.add_scope(planner.task_id, str(kind or "ip"), body, str(reason or "planner"))
        except Exception as exc:
            return f"scope rejected: {str(exc)[:160]}"
        try:
            planner.assets.insert(str(kind or "ip"), body, task_id=planner.task_id)
        except Exception:
            pass
        planner.activity.emit("planner", "scope", f"{kind}:{body}", intent_id=0)
        return "scope added"

    def coverage() -> str:
        """Return tested/total asset coverage for this task."""
        import json as _json

        scope = (planner.store.get(planner.task_id) or {}).get("scope", []) or []
        return _json.dumps(planner.assets.coverage(scope))[:1500]

    def steer_work(intent_id: int = 0, message: str = "") -> str:
        """Send a mid-run course correction to one running intent."""
        body = str(message or "").strip()
        if not body:
            return "rejected: empty message"
        if not planner.store.steer(planner.task_id, int(intent_id or 0), body[:800]):
            return "unknown intent"
        planner.activity.emit(
            "planner", "steer", f"intent #{int(intent_id or 0)}: {body[:200]}", intent_id=int(intent_id or 0)
        )
        return "steer queued"

    def kill_work(intent_id: int = 0, reason: str = "") -> str:
        """Stop one running intent whose whole direction is wrong."""
        if not planner.store.kill(planner.task_id, int(intent_id or 0)):
            return "unknown intent"
        planner.activity.emit(
            "planner",
            "kill",
            f"intent #{int(intent_id or 0)} killed: {str(reason or '')[:160]}",
            intent_id=int(intent_id or 0),
        )
        return "intent killed"

    def upsert_hypothesis(
        text: str = "",
        status: str = "open",
        id: int = 0,
        direction: str = "",
        close_reason: str = "",
        new_evidence: str = "",
        reopen_reason: str = "",
    ) -> str:
        """Create, close or reopen a planner hypothesis with explicit evidence."""
        from modules.loop import hypotheses

        try:
            payload = hypotheses.upsert(
                planner.graph,
                text,
                status,
                node_id=int(id or 0),
                direction=direction,
                close_reason=close_reason,
                new_evidence=new_evidence,
                reopen_reason=reopen_reason,
                activity=planner.activity,
            )
        except ValueError as exc:
            return f"rejected: {exc}"
        return hypotheses.as_json(payload)

    def list_hypotheses() -> str:
        """List open and closed hypotheses with their lifecycle fields."""
        from modules.loop import hypotheses

        open_rows, closed_rows = hypotheses.overview(planner.graph)
        return hypotheses.as_json({"open": open_rows, "closed": closed_rows})

    def record_capability(
        status: str = "held",
        holder: str = "",
        verb: str = "",
        object: str = "",
        evidence: str = "",
        confidence: str = "",
        proving_ids=None,
        asset_ids=None,
        traffic_refs=None,
        close_reason: str = "",
        precondition: str = "",
    ) -> str:
        """Record one exploitation capability as held, required or closed."""
        from modules.loop import capabilities

        try:
            payload = capabilities.record(
                planner.graph,
                status=status,
                holder=holder,
                verb=verb,
                obj=object,
                evidence=evidence,
                confidence=confidence,
                proving_ids=proving_ids,
                asset_ids=asset_ids,
                traffic_refs=traffic_refs,
                close_reason=close_reason,
                precondition=precondition,
                activity=planner.activity,
            )
        except ValueError as exc:
            return f"rejected: {exc}"
        return capabilities.as_json(payload)

    def list_capabilities() -> str:
        """List held, required and closed capabilities."""
        from modules.loop import capabilities

        return capabilities.as_json(capabilities.overview(planner.graph))

    def task_brief() -> str:
        """Return the live coordination snapshot for this task."""
        from modules.loop import task_brief as _brief

        return _brief.as_json(_brief.build(planner.task_id, planner.graph, planner.assets, planner.store))

    def lease_status(intent_id: int = 0) -> str:
        """List live claim leases for this task, optionally one intent."""
        import json as _json

        from modules.loop.leases import LeaseStore

        rows = LeaseStore().list_active(planner.task_id)
        if int(intent_id or 0):
            rows = [row for row in rows if row["node_id"] == int(intent_id)]
        return _json.dumps({"leases": rows}, default=str)[:4000]

    def list_planning_continuations(before: int = 0, limit: int = 10, q: str = "") -> str:
        """List older incomplete checkpoints and blockers across the graph."""
        import json as _json

        from modules.loop import planning_continuations

        return _json.dumps(
            planning_continuations.candidates(planner.graph, before=int(before or 0), limit=limit, query=q),
            default=str,
        )[:4000]

    def knowledge_lookup(source: str = "", query: str = "", limit: int = 5) -> str:
        """Look up ATT&CK, CWE or WSTG entries in the offline knowledge pack."""
        from modules.loop import knowledge_pack

        try:
            return knowledge_pack.render(source, query, int(limit or 5))
        except ValueError as exc:
            return f"rejected: {exc}"

    def world_model_query(query: str = "", source: str = "all", target: str = "", limit: int = 10) -> str:
        """Search the world model, SQLite engine events, campaign timeline, cron, triggers and sessions."""
        from modules.loop import campaign_query

        return campaign_query.query(query, source=source, target=target, limit=limit)

    def record_discovery_coverage(
        host: str = "",
        wordlist: str = "",
        entries_tested: int = 0,
        nested_paths=None,
        parameters_tested=None,
        method_matrix=None,
        static_docs_js_reviewed=None,
        surface: str = "",
    ) -> str:
        """Record the five discovery checks before a route space is declared exhausted."""
        from modules.loop import discovery_gate

        artifact = discovery_gate.DiscoveryArtifact.from_mapping(
            {
                "wordlist": wordlist,
                "entries_tested": entries_tested,
                "nested_paths": nested_paths,
                "parameters_tested": parameters_tested,
                "method_matrix": method_matrix,
                "static_docs_js_reviewed": static_docs_js_reviewed,
            }
        )
        try:
            node = discovery_gate.record(planner.graph, host, artifact, activity=planner.activity, surface=surface)
        except ValueError as exc:
            return f"rejected: {exc}"
        return f"discovery coverage #{node.node_id} for {host}: {artifact.summary()}"

    def discovery_coverage(host: str = "") -> str:
        """List stored discovery artifacts and their missing checks."""
        from modules.loop import discovery_gate

        return discovery_gate.render(planner.graph, host)

    def report_finding(
        name: str = "",
        evidence: str = "",
        severity: str = "medium",
        poe_level: int = 0,
        evidence_quotes: list[str] | None = None,
    ) -> str:
        """Record a finding the planner itself confirmed during assessment."""
        proof = str(evidence or "").strip()
        if not proof:
            return "rejected: evidence is required"
        from modules.lazy_loop import FindingService

        finding = FindingService(planner.task_id, planner.graph, planner.activity, planner.store).report(
            name=name or "planner finding",
            summary=proof[:400],
            poc=proof,
            severity=severity,
            intent_id=0,
            poe_level=poe_level,
            evidence_quotes=evidence_quotes or [],
            auto_verify=True,
        )
        finding.meta["status"] = "identified"
        finding.meta["evidence"] = proof[:2000]
        return f"finding #{finding.node_id} [{finding.meta.get('severity')}] recorded"

    def get_worker_output(intent_id: int = 0) -> str:
        """Return the recorded output lines for one intent."""
        rows = [
            str(record.get("text", ""))[:400]
            for record in planner.activity.read(2000)
            if int(record.get("intent_id", 0) or 0) == int(intent_id or 0)
        ]
        return "\n".join(rows[-40:]) or "no output"

    def add_hint(text: str = "") -> str:
        """Queue one planner hint."""
        body = str(text or "").strip()
        if not body:
            return "rejected: empty hint"
        node = planner.graph.add_node("hint", body[:300], state="pending", meta={"source": "agentic_planner"})
        return f"hint #{node.node_id} queued"

    def prove_goal(goal_id: int = 0, evidence_id: int = 0, evidence: str = "") -> str:
        """Mark a goal met only with a same-task fact/finding as proof."""
        node = planner.graph.get(int(goal_id))
        if node is None or node.kind != "goal":
            return "unknown goal"
        proof_node = planner.graph.get(int(evidence_id or 0))
        if proof_node is None or proof_node.kind not in ("fact", "finding"):
            return (
                "rejected: prove_goal needs evidence_id of a fact/finding in this task; "
                "a text claim cannot close a goal"
            )
        if proof_node.kind == "fact":
            meta = proof_node.meta or {}
            if str(meta.get("confidence", "")).lower() != "observed":
                return "rejected: fact confidence is not 'observed'"
            if not str(meta.get("evidence", "")).strip():
                return "rejected: fact carries no captured evidence"
        else:
            meta = proof_node.meta or {}
            if str(meta.get("status", "")).lower() in ("false_positive", "duplicate", "ignored"):
                return "rejected: finding triage status cannot prove a goal"
            if not str(meta.get("evidence", "")).strip():
                return "rejected: finding carries no captured evidence"
        shortfall = planner._quantitative_shortfall(node.text)
        if shortfall:
            return f"rejected: {shortfall}"
        node.meta["evidence_id"] = proof_node.node_id
        node.meta["evidence"] = str(evidence or proof_node.text)[:1500]
        planner.graph.set_state(node.node_id, "done")
        planner.activity.emit(
            "planner",
            "goal",
            f"goal #{node.node_id} proven by {proof_node.kind} #{proof_node.node_id}",
        )
        return "goal met"

    def finish_plan(summary: str = "") -> str:
        """End this planning turn, refusing while coverage mode has open cells."""
        from modules.loop import coverage_frontier

        if coverage_frontier.enabled(planner.task_id, planner.store):
            total = coverage_frontier.open_count(planner.task_id, planner.graph, planner.assets, planner.store)
            if total:
                preview = coverage_frontier.rows(planner.task_id, planner.graph, planner.assets, planner.store, top_n=5)
                detail = "; ".join(f"#{row['asset_id']} {row['kind']}:{row['value']}" for row in preview)
                more = f" (+{total - len(preview)} more)" if total > len(preview) else ""
                return (
                    f"rejected: coverage mode requires 0 uncovered frontier cells ({total} remaining: "
                    f"{detail}{more}); cover them via record_coverage or disable coverage mode"
                )
        return "plan complete"

    tools = {
        "graph_overview": graph_overview,
        "get_situation": graph_overview,
        "read_situation": graph_overview,
        "list_facts": list_facts,
        "list_findings": list_findings,
        "list_assets": list_assets,
        "list_goals": list_goals,
        "node_detail": node_detail,
        "add_intent": add_intent,
        "todo_read": todo_read,
        "todo_write": todo_write,
        "list_worker_traces": list_worker_traces,
        "get_worker_trace": get_worker_trace,
        "search_all_worker_traces": search_all_worker_traces,
        "list_untested_assets": list_untested_assets,
        "add_task_scope": add_task_scope,
        "coverage": coverage,
        "steer_work": steer_work,
        "kill_work": kill_work,
        "report_planning_wait": report_planning_wait,
        "upsert_hypothesis": upsert_hypothesis,
        "list_hypotheses": list_hypotheses,
        "record_capability": record_capability,
        "list_capabilities": list_capabilities,
        "task_brief": task_brief,
        "lease_status": lease_status,
        "list_planning_continuations": list_planning_continuations,
        "knowledge_lookup": knowledge_lookup,
        "world_model_query": world_model_query,
        "record_discovery_coverage": record_discovery_coverage,
        "discovery_coverage": discovery_coverage,
        "report_finding": report_finding,
        "get_worker_output": get_worker_output,
        "add_hint": add_hint,
        "prove_goal": prove_goal,
        "finish_plan": finish_plan,
    }
    try:
        from modules.loop import tool_rag
        from modules.loop.tool_registry import default_seeds

        if tool_rag.enabled():
            record = planner.store.get(planner.task_id) or {}
            query = " ".join(
                [str(record.get("goal", ""))]
                + [node.text[:100] for node in planner.graph.list("intent")[-4:]]
                + [node.text[:100] for node in planner.graph.list("fact")[-4:]]
            )
            seeds = default_seeds()
            descriptions = {seed.key: seed.desc for seed in seeds}
            parameters = {seed.key: [str(key) for key in dict(seed.schema.get("properties") or {})] for seed in seeds}
            before = len(tools)
            kept = tool_rag.project_names(
                list(tools),
                query,
                descriptions=descriptions,
                parameters=parameters,
                top_k=tool_rag.configured_top_k(),
            )
            tools = {name: tools[name] for name in kept}
            planner.activity.emit("planner", "tool-rag", f"kept {len(tools)}/{before} planner tools")
    except Exception:
        pass
    return tools


def one_shot_plan(planner, pool, members, tools, coverage_block: str, todo_block: str) -> str:
    """Ask the planner for one JSON plan with the situation already in prompt.

    A completion-only local model often repeats an inspection tool instead
    of planning, so the planner tries this single-shot path first: the
    situation block is complete, inspection tools are disallowed and the
    model must answer with add_intent, prove_goal, todo_write or
    finish_plan. Returns the executed tool name, or an empty string.
    """
    try:
        from modules.loop import loop_prompts as _prompts
        from modules.loop.tool_protocol import parse_tool_call

        overview = planner.graph.overview()
        record = planner.store.get(planner.task_id) or {}
        scoped = planner.assets.scoped(record.get("scope", []))
        campaign = planner._campaign_block() if hasattr(planner, "_campaign_block") else ""
        situation = (
            f"Goals: {overview.get('goals', [])}\n"
            f"Assets: {[(asset.kind, asset.value) for asset in scoped][:20]}\n"
            f"Open/running intents: {overview.get('intents', [])}\n"
            f"Facts: {overview.get('facts', 0)} Findings: {overview.get('findings', 0)}\n"
            f"{campaign + chr(10) if campaign else ''}"
            f"{getattr(planner, '_passive_block', '')}\n"
            f"{getattr(planner, '_chains_block', '')}\n"
        )
        from modules.loop.boundary import data_rules_tail

        prompt = _prompts.effective(
            "planner_oneshot",
            {
                "Goal": str(record.get("goal", ""))[:300],
                "Situation": situation,
                "CoverageBlock": coverage_block,
                "TodoBlock": todo_block,
            },
        )
        prompt += data_rules_tail(prompt)
        reply = pool.complete(prompt, max_tokens=2400, members=members, task_id=planner.task_id, role="planner")
        action = parse_tool_call(
            reply or "",
            allowed={"add_intent", "prove_goal", "todo_write", "finish_plan", "finish"},
        )
        if not action:
            planner.activity.emit("planner", "agentic-single-shot", f"no plan action: {str(reply or '')[:300]}")
            return ""
        func = tools.get(action["tool"])
        if func is None:
            return ""
        func(**dict(action.get("args") or {}))
        planner.activity.emit("planner", "agentic-single-shot", f"{action['tool']} executed from one-shot plan")
        return str(action["tool"])
    except Exception as exc:
        planner.activity.emit("planner", "agentic-single-shot", f"failed: {str(exc)[:200]}")
        return ""


def agentic_plan(planner, goals, existing: set[str], triggers) -> list:
    """Let the LLM planner inspect the graph and queue intents."""
    from modules.lazy_loop import build_prompt_context

    if not planner._agentic_enabled():
        return []
    try:
        pool, members = planner._planner_model()
    except Exception:
        return []
    if not members:
        return []
    planner._agentic_available = True
    try:
        from modules.loop.tool_protocol import run_tool_loop
    except Exception:
        return []
    created: list = []
    tools = planner._planner_toolset(created, existing)
    try:
        context = build_prompt_context(
            planner.task_id, planner.graph, planner.assets, planner.store, budget=pool.context_budget(), top=8
        )
    except Exception:
        context = ""
    if "campaign_consolidated" in context and not getattr(planner, "_campaign_context_logged", False):
        try:
            planner._campaign_context_logged = True
            planner.activity.emit("planner", "campaign", "campaign consolidation injected into planner prompt")
        except Exception:
            pass
    trigger_text = ", ".join(str(item.get("kind", "")) for item in (triggers or [])) or "heartbeat"
    goals_block = "\n".join(f"#{g.node_id} [{g.state}] {g.text[:160]}" for g in (goals or [])[:8]) or "(none)"
    try:
        from modules.loop import coverage_frontier, coverage_ledger, problem_domains

        coverage_block = (
            coverage_ledger.render(planner.task_id)
            + coverage_frontier.render(
                planner.task_id,
                planner.graph,
                planner.assets,
                planner.store,
                top_n=int(coverage_frontier.DEFAULT_TOP_N),
            )
            + problem_domains.render(planner.task_id, planner.graph, planner.assets, planner.store)
        )
    except Exception:
        coverage_block = ""
    todo_block = render_todos(planner.todos.as_list())
    finished = [
        n for n in planner.graph.list("intent") if n.state in ("done", "blocked", "exhausted", "timeout", "failed")
    ][-5:]
    finished_block = "\n".join(f"#{node.node_id} [{node.state}] {node.text[:160]}" for node in finished) or "(none)"
    active = [n for n in planner.graph.list("intent") if n.state in ("pending", "open", "running")]
    stalled_lead = ""
    if not active:
        stalled_lead = (
            " No open or running intent exists: deliver the first useful non-duplicate authorized "
            "direction now (or finish_plan only if a real prerequisite blocks it)."
        )
    persona_block = ""
    try:
        from modules import apt_persona as _apt_persona

        _record = planner.store.get(planner.task_id) or {}
        persona_block = _apt_persona.prompt_block_for_task(
            planner.task_id, _record, graph=planner.graph
        )
    except Exception:
        persona_block = ""
    from modules.loop import loop_prompts

    persona_section = f"{persona_block}\n" if persona_block else ""
    campaign_block = planner._campaign_block() if hasattr(planner, "_campaign_block") else ""
    user_prompt = loop_prompts.effective(
        "planner_user",
        {
            "Goal": str((planner.store.get(planner.task_id) or {}).get("goal", ""))[:300],
            "PersonaSection": persona_section,
            "TriggerText": trigger_text,
            "GoalsBlock": goals_block,
            "OpenIntents": ", ".join(sorted(existing)[:12]) or "(none)",
            "FinishedBlock": finished_block,
            "TodoBlock": todo_block,
            "CampaignBlock": campaign_block + chr(10) if campaign_block else "",
            "Situation": context[:2800],
            "PassiveBlock": getattr(planner, "_passive_block", ""),
            "ChainsBlock": getattr(planner, "_chains_block", ""),
            "CoverageBlock": coverage_block,
            "StalledLead": stalled_lead,
        },
    )
    plan_action = planner._one_shot_plan(pool, members, tools, coverage_block, todo_block)
    if plan_action:
        if created:
            if all(g.state == "done" for g in planner.graph.list("goal")):
                return []
            return created
        if plan_action.lower() in ("finish_plan", "finish"):
            return []
    max_turns, max_tokens = 4, 800
    run_deadline = 0.0
    try:
        from modules.loop.deadline import clamp_run_budget

        own_budget = 0.0
        try:
            from core.config import load_payload

            own_budget = float((load_payload() or {}).get("loop_planner_run_seconds", 0.0) or 0.0)
        except Exception:
            own_budget = 0.0
        budget = clamp_run_budget(planner.store, planner.task_id, own_budget)
        if budget.get("timed"):
            run_deadline = float(budget.get("deadline_epoch", 0.0) or 0.0)
            planner.activity.emit(
                "planner",
                "deadline",
                f"task deadline clamp active: run budget {budget.get('effective_sec', 0):.0f}s "
                f"(remaining {budget.get('remaining_sec', 0):.0f}s, final={budget.get('final')})",
            )
    except Exception:
        run_deadline = 0.0
    if run_deadline and run_deadline <= time.time():
        return created
    try:
        result = run_tool_loop(
            pool=pool,
            members=members,
            system_prompt=planner._planner_system_prompt(),
            user_prompt=user_prompt,
            tools=tools,
            max_turns=max_turns,
            max_tokens=max_tokens,
            task_id=planner.task_id,
            finish_tools=("finish_plan", "finish"),
            on_event=lambda kind, text: planner.activity.emit("planner", f"agentic-{kind}", text[:300]),
            deadline=run_deadline,
        )
    except Exception:
        return created
    try:
        from modules.loop import planner_progress

        if created:
            planner_progress.record_created(planner.task_id, len(created))
        else:
            planner_progress.record_empty_round(planner.task_id, "agentic planner queued no intent")
    except Exception:
        pass
    if created:
        planner.activity.emit(
            "planner", "agentic", f"LLM planner queued {len(created)} intent(s) in {result.get('turns', 0)} turn(s)"
        )
    return created


def _host():
    """Return the host module for call-time lookups of shared state."""
    from modules import lazy_loop

    return lazy_loop


class PlannerAccessMixin:
    """Credential, chain, lateral and initial-access candidate rules."""

    @staticmethod
    def _has_creds(target: str = "") -> bool:
        """Return True when host-bound or payload credentials are available."""
        try:
            if target:
                from core.credential_source import resolve_for_host

                sessions_dir = None
                try:
                    from modules import lazy_loop

                    sessions_dir = lazy_loop.SESSIONS_DIR
                except Exception:
                    sessions_dir = None
                if resolve_for_host(target, sessions_dir=sessions_dir, limit=1):
                    return True
        except Exception:
            pass
        try:
            from core.config import load_payload

            payload = load_payload() or {}
            for user_key, pass_key in (
                ("start_user", "start_pass"),
                ("username", "password"),
                ("ruserlogin", "rpassword"),
            ):
                user = str(payload.get(user_key, "") or "").strip()
                secret = str(payload.get(pass_key, "") or "").strip()
                if user and secret:
                    return True
            return bool(str(payload.get("hash", "") or "").strip())
        except Exception:
            return False

    def _campaign_block(self, target: str = "") -> str:
        """Return the bounded campaign-state block for this task's target."""
        try:
            from modules.loop import campaign_state

            host = target or str(_host().resolve_target(self.task_id, self.store, self.graph) or "").strip()
            return campaign_state.render_target_block(host)
        except Exception:
            return ""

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
        operator goal wording. It emits one highest-priority exploration intent
        for any goal whose target has no proven foothold yet: ``gain initial
        access`` for an unknown host, or ``verify existing foothold`` when the
        world model already records the host as exploited, so ``Worker._steps_for``
        verifies/reuses the foothold before replaying exploitation. Once this
        engagement proves a foothold the gate closes.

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
        try:
            from modules.loop import campaign_state

            already_exploited = campaign_state.host_state(target) in ("exploited", "owned", "compromised")
        except Exception:
            already_exploited = False
        summary = f"verify existing foothold on {target}" if already_exploited else f"gain initial access on {target}"
        if summary in existing:
            return None
        anchors = [a.asset_id for a in self.assets.list() if (a.value or "").strip() == target][:1]
        return summary, anchors, [], 10
