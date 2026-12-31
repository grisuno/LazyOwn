# modules/loop

Cohesive behaviour mixins extracted from the two god classes in
`modules/lazy_loop.py` (`Worker` and `LazyLoopEngine`). Each mixin owns one
responsibility so a change to scope policy, worker memory or the recorder proxy
touches a small file instead of the thousand-line host class. The mixins follow
the house pattern already used by
`cli/orchestrator_assets_tabs.py` (`OrchestratorAssetsMixin`): plain classes
that bind to the host object through `self` and carry no state of their own.

## Files

| File | Role |
|------|------|
| `__init__.py` | Re-exports the mixins for `from modules.loop import ...`. |
| `worker_gating.py` | `WorkerGatingMixin`: scope, operating-system and passwordless-sudo gates applied before a command reaches the shell. |
| `command_sanitize.py` | Worker command sanitizer: plausible-flag validation, prose detection, netcat idle-timeout injection, `repair_worker_command` (path stripping, port specs, retarget, canonical BloodHound command repair). |
| `command_surface.py` | Explicit model command surface: `lazyown` (one cmd2/auto verb, headless-interactive refusal) vs `shell` (one external argv program with no shell operators, substitutions, wrappers or interpreter shells; `shell=False`). Missing surface auto-infers only for legacy/model compatibility; invalid requests return model-facing guidance. Port of ARTEX simple-argv + always-allow denylist contracts. |
| `executor_surface.py` | `ExecutorSurface`: dispatches a resolved surface in `lazy_runner.build_executor` — `shell` uses `execute_argv_streaming` (`shell=False`), `lazyown` uses cmd2/sandbox, auto keeps legacy deterministic dispatch. |
| `codemode_lessons.py` | Persisted code-mode repair cheat sheet (`sessions/lazy/codemode_cheatsheet.jsonl` + `.md`): error signature, fix note/diff summary, repair count, resolved flag; newest unique lessons injected bounded and marked untrusted into future code-mode prompts. |
| `channel_secrets.py` | AES-256-GCM sealing of channel passwords (`enc:v1:`) with `LAZYOWN_SECRET_KEY`; plaintext fallback with a one-time warning. |
| `worker_memory.py` | `WorkerMemoryMixin`: durable failure memory, task-scoped vector memory and reactive absorption of command output. |
| `worker_execution.py` | `WorkerExecutionMixin`: command dispatch through the executor or registry, tracked background jobs, the persistent bash session, alias resolution and the deny/auto-approve/missing-binary admissibility helpers. |
| `worker_agentic.py` | `WorkerAgenticMixin`: the guard-enforced tool catalogue, the agent system prompt, the multi-attempt tool-calling session, operator-steer drainage, stop-reason checkpoints and the deterministic LLM step suggestions. |
| `engine_proxy.py` | `EngineProxyMixin`: the `LazyLoopEngine` recorder-proxy lifecycle (`proxy_start`/`stop`/`status`/`env`), per-task traffic ingestion, body search and the retention sweep. |
| `engine_reporting.py` | `EngineReportingMixin`: the engine's read-only output surface — traffic/evidence/findings exports, `status`/`graph_overview`/`graph_context`/`loop_graph` state views, the finding list and the operator `broadcast`/`_broadcast_row`/`broadcast_events` rows. |
| `engine_goals.py` | `EngineGoalsMixin`: CRUD over the objective tree — `add_intent`/`add_hint`, `set_goals`/`edit_goal`/`delete_goal`, and intent deletion (`preview_delete_intent`/`delete_intent`/`_intent_subtree`/`_split_exclusive`). |
| `engine_verdict.py` | `EngineVerdictMixin`: goal evaluation and proof — `goal_met`/`record_fact`/`record_verdict`, `_evaluate_goal`/`_check_goals`/`_goals_met`, `prove_goal`/`_mark_goals_achieved`/`_foothold_proven`/`_foothold_evidence_id`, the terminal auto_pwn fallback and the engagement decision. |
| `engine_tasks.py` | `EngineTaskMixin`: task lifecycle and the concurrency queue — `create_task`/`spawn_task`/`delete_task`, `list_tasks`/`task_graph`/`task_findings`/`task_traces`/`task_node_detail`, `pause_task`/`resume_task`, `set_concurrency`/`admission_check`/`drain_queue`, discard archival, finding-report writeback and the C2 board mirror. |
| `swarm.py` | Flag-gated swarm substrate: SQLite `swarm_claims` table (intent PK + unique task/family/target), transactional claim/claim_next with `lazy_ledger.key_from_command` family dedupe, heartbeat, expired takeover/reap, plus fact-gated `eligible_intents`/`record_scout_fact`/`claim_eligible` (event eligibility without planner round-trips). `intent_eligibility` fails closed on matcher errors; scout facts carry optional TTL and `!`/`retract:`/`negate:` un-claim semantics. `enabled()` defaults false (payload `orchestrator.swarm.enabled` or YAML `swarm.enabled`). |
| `swarm_roles.py` | Heterogeneous roles (scout/codegen/verifier/planner/mutator): per-role `min_model_b` floors, explicit `size_b`/`params_b`, configurable `unknown_size_policy` (`allow|infer|deny`), `high_risk` verifier floor (default 7B), conformance affinity + `verb_index` BM25 bidding, `order_for_role`. |
| `swarm_backpressure.py` | Queue backpressure: cached llama.cpp `/slots` snapshot + scheduler stats; `deterministic` downgrades workers to `scout`, `pause` stops new task admission. Flag-gated and fail-soft. |
| `triage_scheduler.py` | `TriageScheduler` + `estimate_difficulty`: difficulty-triage scheduling for the multi-target queue (easy-first ordering, deadline salvage of partials, stop-loss). Pure; `LazyLoopEngine.drain_queue` uses it when `loop_triage_enabled` is set. |
| `state_db.py` | Shared SQLite WAL substrate (`sessions/db/loop_state.db`, gitignored) with `connect`/`thread_connection`/`ensure_schema`; one file backs claim leases, token usage, the engine event log, the worker message board, loop triggers (`loop_triggers`), the campaign event catalog (`campaign_events`) and campaign cron (`campaign_cron`). |
| `campaign_query.py` | Read-only LLM navigation over the campaign stores: `query(query, source=all|world|hosts|services|vulns|creds|events|campaign|cron|triggers|sessions, target, limit)` returns bounded prompt-ready text merging the compact world model, SQLite engine events, campaign timeline, cron, triggers and session artefacts; exposed as the `world_model_query` tool for planner/worker/triggered lanes. |
| `event_store.py` | `EventStore` + `shared_store()`/`record_outcome`/`fleet_prompt_context`: the SQLite communication node — an append-only `engine_events` table (every OutcomeBus event mirrored by the `loop_state` sink, with automatic `foothold` messages on confirmed shell access) and a `worker_messages` board (`MESSAGE_KINDS`: progress/foothold/note/intel) workers publish to and read cross-task intel from; `fleet_prompt_context` renders the board as a fenced LLM prompt section. Config: profile `worker_comms: {enabled, max_messages, cross_task_only}`. |
| `leases.py` | `LeaseStore`: transactional claim leases keyed by `(task_id, node_id)` — CAS claim under `BEGIN IMMEDIATE`, heartbeat, settle (a settled intent never re-claims), release, fencing tokens (`Lease.token`; stale-token heartbeat/settle/release fail closed) and sweep of provably-dead claims back to pending. `ExplorationGraph.compare_and_claim` acquires the lease before the flock-persist, `set_state` settles/releases on terminal/requeue transitions, `Budget.record_toolcall` heartbeats the claim, and the engine run loop sweeps expired leases each round. Config: orchestrator profile `leases: {enabled, ttl_sec, heartbeat_sec}`. |
| `tokens.py` | `TokenLedger` (SQLite) + `TerminationPolicy`: estimated token spend per task and per intent (prompt/completion characters registered as an `llm_pool` usage sink), a wrap-up reserve kept aside, and the `save_tokens` vs `try_hard` termination modes — `save_tokens` wraps the loop up cleanly when the spend cap is reached (no terminal auto_pwn fallback), `try_hard` degrades to the deterministic layer only (planner stops emitting LLM intents). `Budget.check` reports the token verdict; `Planner.plan` honours `deterministic_only`. Config: profile `termination: {mode, max_tokens_per_task, max_tokens_per_intent, wrapup_reserve_pct, wrapup_reserve_tokens}`. |
| `boundary.py` | Untrusted-data boundary: `fence(label, content)` wraps tool-result/finding blocks in per-instance nonce marker pairs, `code_tail()` returns the fixed code-owned rule text, `check_leakage(prompt)` flags fences that were tampered with, `fence_result` is the short per-tool-result variant. Applied to `build_prompt_context` (digests/findings/facts), `judge_command`, the agent system and launch prompts, and every `agent_runner` tool result. Config: profile `boundary: {enabled}` (default True). |
| `evidence.py` | Verbatim citation verification: `verbatim_contains` (whitespace-normalised), `extract_quote`, and `CitationService.verify/replay/annotate` over the task traffic log. `FindingService.report` stores the extracted quote in the finding meta; `Retester._citation_verdict` returns `reproduced` with zero executions when the quote binds to fresh captured output, before any replay. Config: profile `evidence: {citation_enabled, citation_max_age_sec, replay_enabled}`. |
| `finding_class.py` | Declared finding class + typed evidence predicates (`class_for_finding`, `evidence_supports_class`): class resolves from metadata (vulnclass, then technique id, then a quoted technique id) — never from output keywords — so a T1005 collection dump can never be reported as SQLi; every retest/citation/severity path requires the class's differential predicate before `reproduced` or a high severity. Unknown classes fail open. |
| `planner_bridge.py` | Single-planner-pipeline bridge: `modules.planner` technique candidates (ranked `PlanCandidate` steps) are converted into intent summaries and fed into the loop `Planner._candidates()`, deduped against existing intents. Config: profile `planner: {bridge_enabled}` (default True). |
| `prompt_doc.py` | Loads the authoritative YAML prompt document (`config/loop_prompts.yaml`) with mtime cache, document version/fingerprint and code-owned tails. |
| `harness_prompts.py` | Harness-lane helpers over the YAML document (`goals`/`planner`/`worker`/`mainagent`/`reporter`/`retester` plus wrap-ups). `render_default`/`resolve`/`artifact_tail`/`wrapup_prompt`; overrides come from `prompt_store`. |
| `tool_registry.py` | Built-in `ToolSeed` catalogue (description + schema + lanes), `bindings_for(agent)`, `seeds_for`, scalar `inject_defaults`, and `resolve_tools` — lane filtering, default injection and the exception boundary that turns a handler crash into an `error:` tool result instead of aborting the run. |
| `terminal_reason.py` | `TerminalReason`/`CancelCause` enums, total `reason_to_intent_state` (`done`/`exhausted`/`blocked`/`stopped`), `is_budget_reason`/`is_abort_reason`, and `fallback_summary` for a run that ended without text. |
| `wrapup.py` | `Settlement` policy for the `per_run` and `task_timeout` families: prompt resolution, code-owned disabled tools (worker execution, planner new intents at task timeout) and a bounded settlement turn budget. |
| `vocabulary.py` | Leaf vocabulary shared by the loop family: task statuses, exploration node kinds/states, edge kinds, priorities, evidence roles, traffic kinds and stream limits. It imports nothing from the loop package, so `modules.lazy_loop` and the loop helpers read the same tuples without a cycle. |
| `graph.py` | Exploration graph base extracted from `modules/lazy_loop`: `ExplorationNode`, `ExplorationEdge` and `ExplorationGraph` (id allocation under a commit lock, flock persistence with disk merge, anchors, claim leases), plus fact TTL/retraction (`fact_is_active`, `retract_fact`, `record_fact(ttl_sec=...)`). Persistence shims resolve the leaf modules at call time, keeping the historical `store_path` and `_LEASE_STORE` test seams. |
| `pause_reason.py` | `current_pause` resolves the active loop brake to one reason/detail (operator pause, risk budget with decaying+cumulative counters, backpressure, fact gate) so the engine emits a single `engine/pause_reason` activity line when idle. |
| `state.py` | Loop state stores extracted from `modules/lazy_loop`: `AssetNode`/`AssetGraph`/`AssetGate`, `ActivityLog`, `Frontier`, `Budget` and `RuntimeTracker`. Cross-class helpers still owned by the host (scope matching, gate rules, token guard, wake signalling, mediation telemetry) resolve through call-time lookups so their seams keep working. |
| `traffic.py` | `TrafficMixin`: the append-only traffic ledger (command digest, preview/truncation, raw wire capture, template grouping, search) plus the evidence helpers that bind an exchange to a finding. `modules.lazy_loop.TrafficLog` composes it under the historical name. |
| `model_stream.py` | `ModelDeltaSink` + `AgentEventRouter`: the shared throttled `on_delta` sinks. Model fragments become real `stream`/`think` activity records (not counters) so the C2 live console can render a typing model bubble; the router keeps tool/turn events on their own trace kinds and flushes the buffered tail when a call ends. |
| `side_questions.py` | `SideQuestions`: bounded operator side-question Q&A over task context, persisted per task/session. Dependency access is explicit through `SideQuestionServices` (`graph_factory`, `activity_factory`, `store_path`, `load_json`, `save_json`, `now`) injected at construction; `default_services()` is the single remaining `lazy_loop` seam and exists only for backwards compatibility during the module-by-module `_host()` migration. |
| `intent_text.py` | Leaf intent-text normalisation: `normalize_intent` (digits kept) and `direction_fingerprint` (digit runs collapse to `#`). Consumers must pair the fingerprint with asset or lineage overlap before refusing work. |
| `duplicate_intent.py` | In-flight intent dedupe: same direction fingerprint plus a shared asset, a shared upstream parent, or no bound assets on either side. Wired into the planner's `add_intent`. |
| `hypotheses.py` | Hypothesis ledger with explicit lifecycle: closing needs `close_reason`; reopening needs both `new_evidence` and `reopen_reason`; `guard_intent` refuses variants of a closed hypothesis. |
| `capabilities.py` | Exploitation capability ledger as fact nodes (`held`/`required`/`closed`): mandatory evidence and confidence, proving ids/anchors, `verified` only for held entries with proof, and a bounded planner block. |
| `task_brief.py` | Coordination snapshot for prompts and the `task_brief` tool: active goals, in-flight intents and lease holders, open/closed hypotheses, capabilities, latest facts/findings; agent-derived rows are fenced as untrusted data. |
| `knowledge_pack.py` | Offline ATT&CK/CWE/WSTG lookup (`knowledge_lookup` tool, `lazy_knowledge` CLI): exact ids rank first, keyword matches follow, descriptions are capped, and the pack never touches the network. Data and upstream licenses live in `modules/data/knowledge/` (not AGPL). |
| `identity_diff.py` | Authorization-test comparison of two captured exchanges (`diff_identity` tool, `lazy_diff_identity` CLI, C2 traffic diff): request equality, credential state (`same`/`different`/`not_observed`), JSON-aware response equality, changed top-level field names, and limitations; header values never leave the diff. |
| `discovery_gate.py` | Evidence gate for exhaustion claims: an intent that says a route space is exhausted must first have a discovery fact with a >=50-entry wordlist run, nested paths, parameter tests, a method matrix and static docs/JS review (`record_discovery_coverage` tool). |
| `lessons.py` | Terminal-task lessons (loop B): derives evidence-gated lessons from the task traffic, stores them in the reference corpus and supports `off`/`shadow`/`inject`; inject mode lets the existing fenced reference-lessons prompt block include them. |
| `operator_questions.py` | Worker questions and the answer flow: a `pending` question carries the task, intent, page URL and optional screenshot path; answering it reopens the blocked intent, attaches the answer as an operator steer and wakes the task. Browser hand-offs reuse `browser_sync` cookies and report only the cookie count, never a value. |
| `skill_usage.py` | SQLite skill-request ledger: every explicit `skill` tool call records hit/miss with agent, task and intent attribution; `gaps()` aggregates miss rows into a capability backlog, and metering failures never break the invocation. |
| `task_outcome.py` | Production/cost baseline per task: findings by disposition and severity, retest verdicts, intent states, budget and token spend, activity/traffic volume, skill misses and lessons; persisted to `outcomes.jsonl` at terminal settlement and exposed through C2 and `lazy_task outcome`. |
| `planning_wait.py` | Validates a planner wait: a reason, at least one existing same-task in-play intent or evidence-backed blocked fact, and a revisit condition. `report_planning_wait` refuses anything else. |
| `planning_continuations.py` | Bounded pagination over older incomplete checkpoints/blockers not referenced by in-flight intents, exposed as `list_planning_continuations`. |
| `traces.py` | Shared shaping for the worker-trace tools on both lanes: executed-intent index with state and summary, the three `get_worker_trace` usages (summary flow, keyword filter, at most five full step details with omitted ids reported) and compact keyword hits that keep their intent attribution; workers exclude their own intent. |
| `execution_guards.py` | Pure poll-loop, failure-loop and value-sweep detectors: read-only repeats interleaved with sleeps (response hash optional), canonical failing tool+input+error repeats, and one read-only route probed with distinct inputs that all return the identical response; writes/failures/empty output reset or never count; the worker settles the intent on a trip. |
| `tool_rag.py` | Lexical BM25 projection of an already-bound tool list: core coordination tools always stay, non-core tools are capped at top-k, small catalogues pass through, off by default. |
| `context_telemetry.py` | Size-only per-call LLM context telemetry in the shared SQLite store (system static/dynamic, tools, message roles, tool results, token usage, cache reads), plus grouping summaries. It never stores content. |
| `prompt_cache.py` | Stable-prefix prompt ordering (`order_segments`) and shared-prefix measurement, used by the worker system prompt so sibling intents share the provider cache prefix. |
| `coverage_frontier.py` | Ranked untested scoped assets in coverage mode (kind weight, linked exploration, coverage-record signal), a bounded planner block and the wrap-up gap list. |
| `scan_ingest.py` | Unified nmap/httpx/nuclei/bbot parser into asset/fact/finding rows, with task graph application. |
| `observation_blindspots.py` | Scoped `observation_scope.untested_dimensions` projection; `derive_scope` auto-builds host/path/method/outcome/untested dimensions from a fact transcript so worker facts feed blind spots without manual metadata; newest unresolved blind spots render into the task brief. |
| `planner_progress.py` | Durable planning progress (`running/active/retrying/stalled/needs_attention`) with bounded retry time and reset. |
| `finding_verification.py` | POE L0-L4 verification with verbatim evidence quotes and `verified/unverified/blocked/not_assessed` states; `derive_fields` auto-fills POE L3 + quote from proof bodies when a report omits them. |
| `finding_fingerprint.py` | Deterministic class + asset + endpoint fingerprint; refuses ambiguous axes. |
| `finding_groups.py` | Finding grouping by fingerprint for operator projections. |
| `dreamer.py` | Opt-in, tool-free background consolidation: bounded sanitized sources, cited candidates stored in review batches, lease/cooldown/caps, approval-only write-back as `origin: dreamer` nodes, reject path. |
| `triage_model.py` | Advisory duplicate-finding classifier over a closed candidate list; unparseable/unavailable answers fall back to no opinion and only a confident duplicate changes the caller. |
| `noise_governor.py` | Per-host token bucket, in-flight cap, 429/503 backoff and short GET/HEAD cache for target-directed traffic; best-effort pacing, not a security boundary. |
| `task_fsm.py` | Task status finite state machine (`require_transition`/`can_transition`): active `{queued,running,paused}` → anything, terminal `{done,failed,timeout,exhausted,handoff}` → revive (`running`/`queued`) or idempotent same-state, terminal→terminal raises `InvalidTaskTransition` (a `ValueError` subclass). `TaskStore.set_status` enforces it; `pause`/`enqueue` return `False` gracefully on illegal transitions and `resume` keeps its `paused|queued|exhausted → running` gate. Tests: `tests/test_task_fsm.py`. |
| `context.py` | `LoopPorts`, `LoopContext` and `LoopRuntime`: explicit collaborator ports and the legacy host adapter used while migrating away from the old host helper. |
| `prompt_builder.py` | Deterministic token-budgeted prompt block assembler: stable-prefix ordering, priority packing, omission markers and profile-derived budgets. |
| `llm_scheduler.py` | In-process priority scheduler for local llama.cpp slots with deadline, counters and shared instance. |
| `llm_metrics.py` | SQLite runtime metrics for model calls (duration, queue wait, token estimates, attempts, fallback) with aggregate summaries. |
| `context.py` / `llm_pool.py` rotation | Task LLM chains store `rotate` (per-intent round-robin head) and `exhausted` member names (quota failures stay out of rotation until rebound); `lazy_llm bind ... --rotate` and `lazy_llm rotate on\|off --task T` configure it. |
| `modules/llm_timeouts.py` | Bounded connect / response-header / stream-idle HTTP timeouts (`LAZYOWN_LLM_CONNECT_TIMEOUT`, `LAZYOWN_LLM_RESPONSE_HEADER_TIMEOUT`, `LAZYOWN_LLM_STREAM_IDLE_TIMEOUT`; duration suffixes `ms/s/m/h`; clamped). Streaming responses switch the socket to the idle budget after headers; surfaced by `lazy_llm timeouts` and `/api/loop/llm/profile`. |
| `action_spec.py` | Declarative action-tool catalogue (name, description, schema, lane, preflight contract, effects) consumed by `tool_registry` seeds. |
| `passive_signals.py` | Deterministic zero-LLM lead extraction from recorded HTTP traffic, secret redaction, planner delta memory and worker/API projections. |
| `chain_perceptor.py` | Deterministic precondition -> next-hop chain rules over facts/findings/capabilities/credential metadata; emits planner candidates, prompt block and operator API/CLI projections. |
| `action_tools.py` | Worker action helpers: `skill_plan`, `experiment_record`, `capture_flag`, `install_tool`, pivot state helpers and beacon helpers (`beacon_deploy`, `beacon_status`, `beacon_task`). No target execution; all commands still cross worker preflight. |
| `command_pipeline.py` | Shared preflight pipeline (scope, deny, sudo, binary check, guard verdict, approval policy) delegated by worker side-channel and remote-beacon paths. |
| `candidate_provider.py` | Planner candidate-provider contract and default provider order (objectives, continuations, selectors, lateral); planner owns ranking/dedupe. |
| `surface_manifest.py` | Declarative parity manifest for pages, JSON routes, templates, CLI, TUI tabs and GUI surfaces; tests compare it against blueprint/TUI sources. |
| `skills.py` | Ordered loop skill-pack registry (web → credentials → pivot → postexp → AD → beacon → labs → research), persistent toggles, per-run selection context. |
| `launch.py` | Unified `auto_loop` option schema: parsing, rendering, web normalization and options catalogue. |
| `gym_context.py` | `apply_active_gym_context`: binds unset `lab` to the unique active gym run owning the loop target (explicit run target or scenario default addresses), so skill packs, apt_distil and auto epochs share one gym context. |
| `destructive.py` | Destructive-command pattern catalogue and `confirm`/`deny` classification backing the configurable confirmation bypass. |
| `configurator.py` | Shared configurator service for launch schema, skills, destructive patterns, profiles, pacing, selectors and allowlisted patches. |
| `service.py` | Read-only `LoopService` projections backing the Loop Console JSON routes and new Research page, plus `events_after` SSE replay. |
| `triggered_agent.py` | Event-driven specialist agents: a trigger declaring `agent` + `message` runs a bounded worker/main-style turn with read-only graph tools (`graph_overview`, `task_goal`, `list_findings`, `list_facts`, `node_detail`, `search_traces`) plus the `add_hint` escalation, then writes the reply back as a fact/hint/intent (`action`). `dispatch_hits` runs it in the background; serial triggers share one ordered background thread, `parallel` triggers each get a thread, and in-flight keys stop duplicates. Config: payload `trigger_agents_enabled`, `trigger_agents_tool_calling`, `trigger_agents_max_tokens`, `trigger_agents_context_budget`. Tests: `tests/test_loop_triggered_agent.py`. |
| `loop_triggers.py` SQLite store + `event` kind | `TriggerStore` persists items in `loop_triggers` (`loop_state.db`) with one-time legacy `triggers*.json` import; `TRIGGER_KINDS` adds `event` matching the campaign catalog id (`campaign_events.read_matches`, watermark + digest window) and fired rows carry bounded event evidence for triggered agents. `trigger_policy.seed_store` materializes `config/campaign_events.yaml` and event triggers when seeding defaults. Tests: `tests/test_campaign_events.py`, `tests/test_trigger_policy.py`. |
| `loop_triggers.py` tool-call precision | `TriggerStore`'s `toolcall` branch filters by `tool_names`/`arg`/`tools`, pairs the following `result` row as output and advances a file-order watermark (`ActivityLog.since_marker`), so a trigger fires with tool name + bounded input/output instead of a raw counter. Fired rows carry `merge`/`concurrency`; `merge_hits` collapses duplicates per trigger policy before planner/dispatch. Tests: `tests/test_loop_toolcall_trigger.py`, `tests/test_loop_trigger_merge.py`. |
| `host_triage.py` | Read-only host triage: `/proc/net/tcp` or listener listing, sessions artefacts, log markers (gzip included), proxy+CA process-env injection from `/proc` or dump; JSON findings with caveats/limitations; no sockets or subprocesses. |
| `detection_pack.py` | Built-in project-owned Sigma/YARA/Suricata/indicator pack imported through the threat-intel hub quarantine -> approval flow. |
| `chat_uploads.py` | Safe operator chat attachment storage under `sessions/lazy/uploads/<scope>/<owner>/uploads` (basename confinement, collision suffixes, atomic 0600 writes, 32 MiB per-file / 64 MiB total / 10-file caps, manifest helper). |
| `skill_upload.py` | Hardened skill zip import: traversal/symlink/encryption/unsupported-compression/expansion refusal, `SKILL.md` requirement, staging + atomic rename. |

## How it works

`modules.lazy_loop.Worker` inherits the worker mixins
(`class Worker(WorkerAgenticMixin, WorkerExecutionMixin, WorkerGatingMixin, WorkerMemoryMixin)`)
and `modules.lazy_loop.LazyLoopEngine` inherits the engine mixins
(`class LazyLoopEngine(EngineTaskMixin, EngineGoalsMixin, EngineVerdictMixin, EngineReportingMixin, EngineProxyMixin)`),
leaving only the core round/run orchestration on the host class.
Method resolution keeps the public surface identical, so every caller that used
`worker._os_gate(...)`, `worker._run(...)`, `worker._agentic_try(...)`,
`engine.proxy_start(...)`, `engine.create_task(...)`, `engine.add_intent(...)`,
`engine.prove_goal(...)` or `engine.export_findings_report(...)` keeps working
without change. The mixins never import `lazy_loop` at module load time;
module-level helpers that still live in `lazy_loop` (`_store_path`, `_now`,
`AssetGate`, `FindingService`, `LlmPool`, `constraint_block`,
`build_prompt_context`, `task_llm_chain`, `plausible_command`,
`MAX_WORKER_STEPS`) are imported lazily inside the methods that need them,
matching the dominant import style of `lazy_loop.py` and keeping the dependency
acyclic. Names used only in type annotations are imported under
`if TYPE_CHECKING:` so they never execute at runtime.

Collaborators the mixins rely on are set by `Worker.__init__`
(`self.activity`, `self.store`, `self.task_id`, `self._fact_store`) and the two
helpers that remain on the coordinator (`self._target_for`,
`self._resolved_command`).

## Adding a mixin

1. Create `worker_<concern>.py` with a `Worker<Concern>Mixin` class holding the
   methods for one responsibility only.
2. Keep every cross-module dependency on `lazy_loop` as a lazy import inside the
   method; import stable providers (for example `modules.loop_guardrails`) at
   module level.
3. Re-export the class from `__init__.py` and add it to the `Worker` base list.
4. Delete the moved method bodies from `modules/lazy_loop.py`.
5. Run the loop test suite (`pytest tests/test_lazy_loop.py tests/test_asset_gate.py`
   and the scope/evidence suites) to confirm the public surface is unchanged.

## Adding a substrate module

The leases/tokens/boundary/evidence/planner_bridge files are not mixins but
standalone contracts the god class delegates to (composition over a growing
`lazy_loop.py`). Follow the same pattern: one file per contract, config read
from an orchestrator profile section (fallback < YAML profile < payload
`orchestrator.<section>`), SQLite persistence through `state_db` when the
concern needs transactional cross-process semantics, and pytest coverage in a
dedicated `tests/test_loop_<concern>.py`.

## Harness port modules

The loop now runs one harness path (the planner is the sole intent generator;
the deterministic keyword path is an offline/no-model fallback). The modules
below are the single homes for that contract:

| Module | Contract |
|--------|----------|
| `harness_prompts.py` | English prompt catalogue for goals/planner/worker/main/reporter/retester plus the two wrap-up families; editable body + code-owned artifact tail. |
| `tool_registry.py` | `ToolSeed` catalogue (description, schema, lanes), `bindings_for(agent)`, scalar defaults and `resolve_tools` with the exception boundary. |
| `terminal_reason.py` | `TerminalReason`/`CancelCause` enums, total intent-state mapping and `fallback_summary`. |
| `wrapup.py` | `Settlement` policy for `per_run` and `task_timeout`: prompt, disabled tools and turn budget. |
| `goal_agent.py` | Goals lane: constraints, minimal scope and verifiable goals through `set_constraints`/`add_task_scope`/`set_goals`, with the deterministic extractor as fallback. |
| `planner_agent.py` | Planner contract: intent normalisation/signature dedupe, asset/parent validation, quantitative proof shortfall, plus the planner toolset, one-shot plan and agentic plan (the `Planner` methods delegate here). |
| `worker_agent.py` | Worker lane contract: `WriteCounts`, planning-tool narrowing (`narrow`/`narrow_specs`), settlement removal (`settlement_toolset`/`settlement_specs`, including shell tools) and terminal-state mapping. |
| `deadline.py` | `TaskClock`, settle drain plan, first-writer-wins terminal guard and the final planner directive; `LazyLoopEngine.run` settles an expired task through `_settle_deadline` before any new round. |
| `admission.py` | FIFO `AdmissionController` with durable queue stamps and reconciliation. |
| `cold_graph.py` | Pure hot/cold set algebra, content versions, block signatures and sibling grouping. |
| `findings_flow.py` | Finding identity (`finding_id` vs node id), evidence versioning, retest gate and deepen prompt. |
| `intercept_rules.py` | First-match priority rules, strict judge verdict parser and fail-closed decision; `Guard.check` evaluates rules through it. |
| `llm_router.py` | Error classes (quota/transient/hard/empty), 1m/5m/30m breaker ladder, quota-only chain advance and stream failover guard. |
| `../traffic/blob_store.py` | Content-addressed body store: inline small bodies, atomic spilled blobs, hash/length verification. |


## Remaining ARTEX parity surfaces

- `runtime_risk.py`: persisted runtime policy (`policy`, `set_policy`), `decisions`/`decision_summary`, TTL/cap taint (`tainted_tasks`), credential-path/process-tamper/exfil-chain/secret-env/anti-trap signals and `read_only_mode`.
- `egress_guard.py`: persisted policy (`set_config`), port filtering, `enforcing`/`allows_all`, `uses_non_proxy_egress`.
- `guard.py`: risk assessment always runs alongside intercept rules; egress bypass denial before execution.
- `loop_audit.py`: re-chained trim, `events`, `verify_task`, `health`.
- `threat_intel_hub.py`: rule status transitions/versions, feed enable, quarantine resolve, size caps.
- `detection_validation.py` / `security_evolution.py`: validation run/report, findings-from-validation, proposal reject, policy snapshot, release package/key status.
- `llm_pool.py` / `task_records.py`: raw record filter/delete, conversation pin/rename metadata.


- `asset_dsl.py`: field/operator/boolean asset query DSL shared by `/api/loop/assets` and the Assets UI.
- `log_tail.py`: bounded redacted root-log ring backing `/loop/logs` and `/api/loop/logs/{history,stream}`.
- `state.py` AssetGate: enabled/expiry rule metadata and flat `list_rules` API.
- `engine_goals.py`: enrich writes discovered IPs and HTTP attrs into the global asset graph.


## Context, archives, MCP and evidence parity

- `noa.py`: opt-in model-driven context takeover; archives raw messages/text under `noa_<task>/`, summarizes through the LLM pool or deterministic extractor, restores archives into `ConversationStore`, and exposes worker tools plus `/loop/context`.
- `blackboard.py`: recursive live read-only inheritance view over `source_task_ids` (facts, findings, goals, scope); rendered into prompts and exposed at `/api/loop/task/<id>/blackboard`.
- `task_archive_package.py`: self-contained `.tar.zst` task packages (task/graph/conversations/traffic+wire/evidence/NoA/LLM records) with SHA-256 manifests and persisted archive/restore/delete jobs (`/loop/archives`).
- `mcp_registry.py`: upstream MCP server registry (stdio/http/sse), TTL tool-discovery cache, invocation and `mcp__<server>__<tool>` agent tool specs (`/loop/mcp`).
- `evidence_blobs.py`: content-addressed raw evidence blob store with SHA-256 verification, ranged reads, finding links and task-archive export/import.
- `report_bundles.py`: per-finding report bundle JSON (evidence/traffic/raw checksums/activity) and stale-report freshness warnings.
- `deadline.py`: `clamp_run_budget`/`clamp_duration` fold task deadlines into worker/planner/tool-loop budgets.
- `modules/custom_tools.py` + `modules/openai_responses_model.py`: custom tool CRUD/editor/test and OpenAI Responses API provider.


## Operator administration parity (task/finding/intercept/agent/assets)

- `task_admin.py`: task metadata/delete/batch control, goals/scope/constraints CRUD, attached assets, asset-refs/intent-assets/coverage-graph, intent control/message/rerun, task LLM resolution.
- `finding_workflow.py`: cross-task finding catalogue/groups/stats/asset-tree/export (Markdown/JSON/ZIP), lineage, deepen follow-up intents, persisted `RetestStore` history, patch/delete.
- `intercept_admin.py`: rich intercept rule CRUD with expiry/tool-name matching, tool-config allowlist, judge config/usage, approval history/detail/execution, global/task asset block-allow rules.
- `conversation_admin.py`: conversations over `TaskChat` sessions (CRUD/messages/stop/batch delete) and persisted side-question request lifecycle with idempotent request ids and cancel/events.
- `observability.py`: token usage/daily/conversation stats, command/tool stats, built-in/custom tool catalogue and overrides, skill inventory/missing/usage, LLM models/test/pool/retry-policy/profiles/records helpers.
- `agent_admin.py`: built-in/custom agent CRUD, prompt overrides/versions/variables/preview, wrap-ups, agent→MCP/skill visibility, trigger editing.
- `asset_admin.py`: global asset CRUD/counts/DSL, company CRUD/scopes/asset counts/reattribution, ScopeSentry status/datasource/projects/tasks.
- Blueprints `lazyc2/blueprints/loop_admin.py` and `lazyc2/blueprints/loop_agents.py` expose the `/api/loop/*` and upstream-compatible `/api/tasks/*`, `/api/exploration/findings/*`, `/api/agents/*`, `/api/companies/*`, `/api/sync/scopesentry/*`, `/api/workspace/*` routes.


## Legacy/v1 API compatibility layer

- `settings.py`: persisted runtime settings (`loop_settings` table) with validation, secret presence flags, web-search probe and Python interpreter detection; `/api/settings*` and `/loop/settings`.
- `skills_admin.py`: safe filesystem skill manager (create/list/meta/files/dirs/delete/upload with SKILL.md marker protection, traversal/symlink refusal and size caps); `/api/skills*`.
- `lazyc2/blueprints/loop_compat.py`: upstream-compatible `/api/logs*`, `/api/traffic*`, `/api/exploration/*`, `/api/chat*`, `/api/mcp*`, `/api/notify*`, `/api/update/*`, `/api/settings*`, `/api/skills*`, finding traffic binding (`/api/exploration/findings/<id>/traffic*`) and intercept pending/decide/task aliases.
- `lazyc2/blueprints/loop_security_v1.py`: complete `/api/v1/security/*` surface over `threat_intel_hub`, `rbac`, `runtime_risk`, `loop_audit`, `safety_lab`, `detection_validation` and `security_evolution`.
- `safety_lab.py`: seeded/custom versioned scenarios and persisted runs (CRUD/enable/run/run-all/runs/summary).
- `detection_validation.py`: plan cases, approve/run/import structured results or csv/jsonl/syslog exports, cancel with reason, run-scoped report.
- `security_evolution.py`: finding severity/status/confidence/evidence metadata, proposal root-cause/change-summary/risk, last regression gate lookup, release ref resolution by id or version.
- `threat_intel_hub.py`: feed source metadata, source document sync summaries, indicator JSON import, STIX object storage and import/listing.
- `rbac.py`: optional password hashes (PBKDF2-SHA256), numeric ids, user CRUD helpers and account-first authorization.
