# LazyOwn - Hermes Agent Context

Project: LazyOwn RedTeam Framework
Repo root: the working directory that holds `payload.json` and `lazyown.py`
Language: Python 3.11+, Bash
Domain: penetration testing, red teaming, C2 operations

> **Role routing:** this file is for an agent that modifies the repository.
> `CORE.md` is for an agent that consumes LazyOwn as a dependency. `CLAUDE.md`
> is the shared durable contract. Load only the file that matches the role.

---

## What this project is

LazyOwn is a professional pentest/red-team framework:

- **CLI** (`lazyown.py`): cmd2 shell with 1178 commands and 130 aliases covering the full kill chain.
- **C2** (`lazyc2.py`): Flask + Socket.IO web dashboard, beacon protocol, phishing, multi-operator collaboration.
- **MCP** (`skills/lazyown_mcp.py`): 839 tools exposing the framework to AI agents.
- **DB** (`modules/db.py`): SQLite database layer — workspaces, hosts, services, vulns, creds, loot, notes, nmap import.
- **Module Registry** (`modules/module_registry.py`): Catalog of 120+ modules from lazyaddons, plugins, tools, playbooks — search, use, run workflow.
- **Payload Factory** (`modules/payload_factory.py`): Native payload generation (reverse shells, PowerShell, shellcode) with format conversion.
- **Resource Scripting** (`modules/resource_script.py`): Enhanced `.ls` scripts with variables, if/while/for, macros, spool.

All configuration lives in `payload.json`. All campaign state lives in `sessions/` (gitignored, never delete without confirmation).

---

## Architecture

```
Hermes Agent -> MCP -> skills/lazyown_mcp.py -> lazyown.py (CLI) / lazyc2.py (C2)
                                   |
                            payload.json (config)
                                   |
                            sessions/ (state)
```

- `utils.py`: shared helpers, Config class, run_command wrapper. Imported by both CLI and C2. Also `resolve_alias` (single shell-alias resolver for runner + workers).
- `skills/`: MCP server, autonomous daemon, hive mind, SWAN (MoE+RL), policy engine, parquet DB.
- `modules/`: LLM clients, blueprints, world model, playbook engine, **db (SQLite)**, **module_registry (120+ modules)**, **payload_factory (native payloads)**, **resource_script (enhanced `.ls` scripts)**, **lazy_hebb (zero-inference inter-agent memory)**, **orchestrator_config (YAML profiles)**, **chain_registry/chain_runner (chain v2)**, **outcome_bus (sink fan-out)**, **emulation_runner (Atomic execution)**, **metasploitable_gym (MS2 matrix)**, **gym_registry (YAML gyms + world-model runs)**, **addon_updater (git updates)**, **loop_preflight (target/labs liveness before a loop spends rounds)**, **loop_audit (per-task campaign timeline: every command, worker, judge verdict, opsec, outcome)**, **loop_limits (canonical loop defaults/caps)**, **nmap_fingerprint (shared defusedxml nmap parser + ServiceInfo)**, **service_aliases (one home for the three alias tables)**, **ss_cve_context (keyless CVE intel blocks for LLMs from `ss` output)**, **behavior_id (behavioral service identification: banner claims double-checked against observed protocol behavior)**, **masquerade_proxy (machine-wide fake-stack shield proxy)**, **lazy_feeds (YAML-declared CVE feeds -> exploit stock + CVE/CWE/ATT&CK/version intel)**.
- `parquets/`: columnar knowledge bases (GTFOBins, LOLBas, MITRE ATT&CK).
- `lazyaddons/`: 124 YAML tool integrations. `plugins/`: Lua + YAML plugins. `tools/`: pwntomate auto-jobs.

---

## Security hardening (SDD+TDD+BDD)

Critical security fixes applied with full test coverage. Run: `pytest tests/test_security_hardening.py tests/test_security_hardening_v2.py tests/test_security_hardening_v3.py tests/test_security_hardening_v4.py -v`

| Fix | File | Contract |
|-----|------|----------|
| SQL injection prevention | `modules/db.py` | Table name allowlist via `VALID_TABLES` frozenset |
| LIKE escape injection | `modules/db.py` | Special LIKE chars escaped with `ESCAPE '\\'` |
| Timing-safe auth | `lazyc2.py` | `hmac.compare_digest` replaces `==` in `check_auth` |
| SafeRunner shell=False | `core/safe_subprocess.py` | `subprocess.run(argv, shell=False)` |
| pickle removed | `utils.py` | RCE vector eliminated |
| Hardcoded secrets removed | `utils.py` | `secrets.token_hex`/`secrets.token_urlsafe` at runtime |
| Config constants consolidated | `modules/ai_fallback.py`, `cli/commands/ai.py` | Import from `modules/llm_factory` |
| Credential encryption logging | `modules/db.py` | Warnings instead of silent plaintext fallback |
| CORS dev fallback expanded | `lazyc2/security/cors.py` | Always includes `127.0.0.1` + `localhost` + `lhost` |
| Hardcoded credentials removed | `cli/commands/postexp_migrated.py`, `cli/commands/report_migrated.py`, `cli/commands/exploit_migrated.py`, `templates/index.html` | All passwords read from config or require explicit input |
| Command injection in AI module | `cli/commands/ai.py` | `os.system` replaced with `subprocess.run` list-form; API key via env var |
| SSH credential injection | `cli/commands/postexp_migrated.py` | `sshpass -e` + `SSHPASS` env var replaces `sshpass -p` |
| DNS command allowlist | `lazyc2.py` | `_DNS_COMMAND_ALLOWLIST` frozenset + length cap |
| Safe shell execution | `cli/commands/misc_migrated.py` | `do_sys` uses `subprocess.run` with output capture |
| Credential encryption at rest | `modules/phishing_orchestrator.py` | AES-256-GCM encryption for harvested passwords |
| URL injection prevention | `poc_tui/plugin_loader.py` | `_validate_clone_url` rejects metacharacters; git clone uses subprocess list-form |
| os.system eliminated | `modules/morse.py`, `modules/c2_builder.py`, `modules/bot.py`, `modules/ia_*.py` | Replaced with subprocess.run or Python-native operations |
| shell=False enforced | `lazyc2.py` | `execute_command` uses `shlex.split` + `shell=False` |
| Hardcoded paths removed | `telegram_hermes.py`, `modules/c2_builder.py`, `cli/commands/anti_forensics.py` | Replaced with Path.home() or shutil.which |
| Placeholder injection prevention | `modules/conditional_hooks.py` | `shlex.quote` applied to all placeholder values before shell insertion |
- `core/hardening.py`: Centralized security primitives — `safe_subprocess_run`, `safe_clipboard_copy`, `set_sshpass_env`, `escape_html_content`, `safe_path_join`, `validate_host`, `validate_network_cidr`, `validate_port_spec`, `require_encryption_key`, `defused_xml_parse`, `sanitize_filename`.
- `core/safe_exec.py`: Safe command execution — `safe_system`, `safe_run_argv`, `safe_run_shell`, `safe_clear_screen`, `validate_url`, `safe_git_clone`, `safe_ip_show`, `safe_find_tool`, `safe_file_read`.
- `cli/commands/`: CommandSets for **db_***, **search/use/back**, **generate**, **resource** — auto-registered at boot.

---

## Coding standards (check before editing)

1. English only — identifiers, strings, logs, docstrings.
2. No comments — self-explanatory names + docstrings only.
3. No emojis in code/logs/docs (banners excepted).
4. Docstrings on every public function/class (Args/Returns/Raises).
5. No magic numbers — constants in Config or UPPER_SNAKE_CASE module-level.
6. No hardcoded paths/ports/IPs/wordlists/creds — use `payload.json`.
7. SOLID: single responsibility, open for extension, Liskov-compatible selectors, small interfaces, depend on abstractions.
8. Every new directory gets a `README.md` immediately.

---

## How to add a new CLI command

New commands go in a `cli/commands/<module>.py` `CommandSet`, not in
`lazyown.py`. The command migration is complete: `lazyown.py` holds the
`LazyOwnShell` skeleton and startup wiring, while ~880 `do_*` methods live
in auto-discovered `CommandSet` modules under `cli/commands/`
(`cli/registry.py` registers them at boot). Do **not** add new `do_*`
methods to `lazyown.py` — that re-grows the god class and splits dispatch
across two models.

1. Add `do_<name>(self, line)` to the right `CommandSet` subclass of
   `cli.commands._base.LazyOwnCommandSet` under `cli/commands/`, grouped
   by kill-chain phase (recon, enum, exploit, ...). Create a new module +
   `CommandSet` (plus `README.md`) only when no existing phase module fits.
2. Read inputs from `self.params` (payload.json) — the base class
   forwards unknown attribute reads to the bound shell, so `self.params`,
   `self.scripts` and shell helpers work verbatim inside a `CommandSet`.
   Never accept rhost/lhost as positional args when in payload.
3. Validate with `check_rhost` / `check_lhost` / `check_lport` from `utils.py`.
4. Execute via `run_command(cmd_str)` — captures output, strips ANSI, CSV-logs.
5. Write artefacts to `sessions/...` with stable filenames.
6. Add one natural short alias (or none).
7. If the command has a kill-chain phase, add it to the bridge catalog so `auto_loop` sees it.

Reserve `lazyown.py` edits for shell-skeleton concerns (startup hooks,
prompt/chain engine, scope guard, tool/plugin/adversary registration).

Do NOT import `lazyc2` from CLI. Do NOT write to `payload.json` outside `do_assign` / `do_set` / `lazyown_set_config`.

---

## Hermes integration

### Loading this skill

```bash
# Option A: install from repo (run from the repository root)
hermes skills install skills/lazyown/SKILL.md

# Option B: auto-discovered via AGENTS.md when the cwd is the repository root
```

### The LazyOwn Soul

Read `soul.md` at the start of every engagement. It is the operating philosophy — not documentation, not rules, but the spirit that guides every decision.

```bash
cat soul.md
```

Key principles: evidence over assumption, abstraction over mechanics, phase discipline, situational awareness first, the 80/20 rule, document for the next shift, ask the machine when uncertain, professional over theatrical, configuration is code, collaboration is not optional.

### MCP registration

```bash
bash scripts/setup_hermes_mcp.sh
```

### Key files Hermes should read

| File | When | Why |
|------|------|-----|
| `payload.json` | Every turn | Active config — rhost, lhost, domain, creds, flags |
| `sessions/scan_<rhost>.nmap` | Before recon | Prior scan results — never re-run if exists |
| `sessions/world_model.json` | Before decisions | Current phase, discovered hosts, creds, access level |
| `sessions/objectives.jsonl` | Before planning | Active attack objectives queue |
| `sessions/credentials*.txt` | Before lateral/privesc | Captured creds for target |

---

## Essential MCP tools (7)

| Tool | When to use |
|------|-------------|
| `lazyown_campaign_sitrep` | Start of every shift. Aggregates all campaign state |
| `lazyown_session_init` | Start of every session. Checks scans, phase, objectives |
| `lazyown_set_config` | Set target, attacker IP, domain, credentials |
| `lazyown_run_command` | Execute any LazyOwn shell command (alias auto-injects payload.json) |
| `lazyown_auto_populate` | After any nmap scan — parses XML into world_model |
| `lazyown_facts_show` | After auto_populate — displays discovered ports, services, versions |
| `lazyown_recommend_next` | When unsure what to do — Groq ranks 3-5 next commands |

For the full 839-tool reference see `skills/lazyown.md`.

---

## Hermes-native workflows

- Use `todo` tool to track objectives derived from `lazyown_inject_objective`.
- Use `delegate_task` for parallel research (CVE analysis, exploit search, OSINT).
- Use `cronjob` for scheduled recon scans or beacon health checks.
- Use `session_search` to recall past LazyOwn sessions and avoid repeating failed approaches.

---

## Troubleshooting

**MCP tools not appearing**: run `/reload-mcp` or restart Hermes session.

**LazyOwn shell not responding**: check that `payload.json` exists and has `rhost` set.

**Sessions/ files missing**: verify you are in the repository root and `sessions/` is writable.

**C2 not starting**: ensure `lhost` and `c2_port` are set in payload.json; check `cert.pem` / `key.pem` exist.

---

## Branching model for autonomous agents

LazyOwn uses three branches. Autonomous agents (Claude, Groq, SWAN) operate on `dev`.

| Branch | Purpose | Agent role |
|--------|---------|------------|
| `dev`  | Active development, daily commits, feature integration. | **Agents work here.** Human operator reviews and merges. |
| `pp`   | Pre-production / staging. QA and integration tests. | Read-only for agents. Promotion from `dev` is human-approved. |
| `main` | Production releases. Tagged releases only. | Read-only for agents. `DEPLOY.sh` runs here. |

### Rules for agents

- Start every session on `dev`, but SYNC it with `main` first: `git fetch origin main dev && git checkout dev && git merge --ff-only origin/main || git merge --no-edit origin/main`. Verify with `git merge-base --is-ancestor origin/main HEAD`. Never work on a stale `dev`.
- Never commit directly to `main` or `pp`.
- Feature branches: `feature/<description>` cut from `dev`.
- Hotfix branches: `hotfix/<description>` cut from `main`, then back-merge to `pp` and `dev`.
- When instructed to release, create a PR from `dev` to `pp` (or `pp` to `main`) and request human approval.

---

## Documentation hierarchy

| File | Lines | Purpose |
|------|-------|---------|
| `ESSENTIALS.md` | ~120 | 18 core commands for 80% of use |
| `CHEATSHEET.md` | ~300 | ~40 frequent commands by user goal |
| `QUICKSTART.md` | ~140 | First-time setup and onboarding |
| `skills/lazyown/SKILL.md` | ~120 | Hermes skill definition |
| `skills/lazyown.md` | ~1600 | Complete 839-tool MCP playbook |
| `COMMANDS.md` | ~1600 | Full 1178-command reference (auto-generated) |
| `CLAUDE.md` | ~540 | Architecture and developer reference |

---

## Connectivity Contracts (v3 — unified killchain)

These modules were created to close the gaps between kill-chain phases,
suggestion surfaces, and operational state. Each file is autonomous with a
single contract.

### Deduplication contracts (v5 — one implementation per concern)

| Concern | Single home | Delegating surfaces |
|---------|-------------|---------------------|
| Addon runtime args + command render | `core/addon_args.py` (`extract_cli_args`, `render_command`) | `utils.replace_command_placeholders`, `cli/command_registration.py` `wrapper_yaml`, `cli/commands/lazyops.py` `lazy_addon run`, `poc_tui/plugin_loader.py` `_replace_placeholders` — `<addon> --arg1 v1 --arg2 v2` maps to `{argN}` placeholders (CLI > addon YAML `args:` defaults block > live params; unresolved `{argN}` tokens drop with the preceding flag; values shlex-quoted; `tests/test_placeholder_coverage.py` exempts `argN` tokens) |
| Headless-safe operator prompt | `cli/commands/_base.py` `LazyOwnCommandSet.ask` (+ TTY-safe `utils.prompt`) | every migrated `do_*` (scan.py converted 142 raw `input()` → `self.ask`); non-TTY returns the default, never blocks the loop |
| Command catalogue data | `modules/data/command_catalog.yaml` (360 curated rows) | `CommandCatalog._populate` loader; selectors/dispatcher unchanged |
| Loop task/operator stores | `modules/loop/stores.py` (`TaskStore`, `TodoStore`, `TaskTemplate`, `TaskCategory`, `CompanyScope`, `ToolCatalog`, `InterceptQueue`, `Notifier`, `LazyTask`) | re-exported from `modules.lazy_loop` (test seams `STORE_DIR`/`_store_path` patches resolve at call time through the shims) |
| C2 decoy mode | `lazyc2/extensions/decoy.py` `decoy_response` | monolith `decoy()` delegates; blueprint routes call it directly |
| Compliance surfaces | `lazyc2/blueprints/compliance.py` | monolith `/compliance*` routes removed; registered in `register_blueprints` |
| Raw subprocess ratchet | `tests/test_subprocess_ratchet.py` (AST count ≤ 360 ceiling) | new execution must route through `core.safe_exec` / `core.safe_subprocess`; lowering the ceiling is the only allowed change |
| Loop CLI entry | `modules.lazy_runner.run_loop_command` | `lazy_loop`, `auto_loop`, MCP `lazyown_auto_loop` (all parse once, gate once: budget-confirm, preflight, bootstrap, audit) |
| Campaign consolidator + ML | `modules/loop/campaign_consolidator.py` (`consolidate`, `list_campaigns`, `prompt_block`, `ml_report`, `prompt_ml_block`) + CLI `campaign consolidate|ml` + `/loop/campaign` console | `/api/loop/campaign/list`, `/api/loop/campaign/consolidated[?ml=1]` and `/api/loop/campaign/ml` (operator session gated); `build_prompt_context` and `worker_lazymode._codemode_prompt` inject the bounded `campaign_consolidated` fence (tasks, findings, aggregated commands, repeated errors/blocked patterns, EDR/TTD, artifacts, avoid/already-done list). ML report: similar-campaign comparisons, per-metric linear trends/regressions, next-point projections, threat model (TTPs/vulnclasses/personas) and defense model (vendor coverage/triggers/gaps). Tests: `tests/test_campaign_consolidator.py` |
| Loop Console (C2 visual) | `lazyc2/blueprints/loop_console.py` + `static/js/loop_console` + `static/css/loop_console.css` | `/loop` board, task-detail tabs (overview/live/graph/coverage/coordination/context/lessons/dreamer/findings/intercept/sessions/report), findings/traffic/assets/agents/llm/intercept/chat/catalog/events/cron/world pages; delegates to the existing engine/stores, operator-session + CSRF gated. Engine mode `loop_engine` (`harness`/`classic`) and prompt/wrap-up overrides via `modules/loop/prompt_store.py` + `harness_prompts.effective*`. Tests: `tests/test_c2_loop_console.py`, `tests/test_loop_console_loop_surfaces.py`; docs `docs/loop-console.md` |
| Campaign events catalog + `event` trigger | `modules/campaign_events.py` (`campaign_events` SQLite table in `loop_state.db`, YAML seed `config/campaign_events.yaml`, watermark+digest matcher) + `modules/loop_triggers.py` (`TriggerStore` in `loop_triggers` SQLite, legacy `triggers*.json` one-time import, `event` kind) | `trigger_policy.seed_store` materializes catalog + event triggers on default seed; `ChainRunner._publish_result` publishes `chain_finished`/`chain_failed` with failed steps/failure classes/fallback/gym metadata; `triggered_agent` receives event evidence details; legacy `event_config.json` untouched. Tests: `tests/test_campaign_events.py`, `tests/test_chain_failure_events.py` |
| Persistent campaign cron | `modules/campaign_cron.py` (`campaign_cron`/`campaign_cron_runs` tables, `parse_schedule`/`next_run_for`, atomic `run_due`, apscheduler-or-thread ticker) | engine round stage `cron` (`modules/loop/engine_core.py`), daemon role `campaign_cron_loop`, CLI `cron`/`lazy_cron`, MCP `lazyown_cron_schedule` and lazy_orchestrator Cron tab (`cli/orchestrator_assets_cron.py`) all delegate. Tests: `tests/test_campaign_cron.py` |
| Compact full world model + LLM navigation | `modules/world_model_compact.py` (`render_compact`, `render_full_block`, `host_lines`, `session_artifacts`) + `modules/loop/campaign_query.py` (`query`, `tool`) | prompt builders `build_prompt_context` and `worker_lazymode._codemode_prompt` inject the fenced full block; `campaign_state._world_lines` delegates to `host_lines`; `world_model_query` tool registered for planner/worker/triggered lanes; loop console `/api/loop/world[/query]`. Tests: `tests/test_world_model_compact.py` |
| Loop process environment | `modules/orchestrator_config.py` (`environment`, `applied_environment`, `ad_lab_install_path`) | YAML profile `environment` and payload `orchestrator.environment` resolve `LAZYOWN_AUTONOMOUS`, `AUTO_CHAIN_SELECTOR`, `AUTO_CHAIN_SELECTOR_LAB` and `AD_LAB_INSTALL_PATH`; TUI fields persist them, `run_loop` applies them around direct and multi-target runs, explicit process exports win, and the chain selector reads the configured fallback. Tests: `tests/test_orchestrator_yaml.py`, `tests/test_lazy_runner.py`, `tests/test_chain_selector.py`, `tests/test_lazy_orchestrator.py` |
| Loop defaults/caps | `modules/loop_limits.py` | `lazy_runner`, `loop_manager`, MCP `loop_smoke` |
| Offline knowledge pack | `modules/loop/knowledge_pack.py` + `modules/data/knowledge/` (ATT&CK/WSTG/CWE, own licenses) | `knowledge_lookup` planner/worker tool, `lazy_knowledge` CLI; exact ids rank first, descriptions capped, never network |
| Identity diff | `modules/loop/identity_diff.py` | `diff_identity` worker tool, `lazy_diff_identity` CLI, C2 `/api/loop/task/<id>/traffic/<digest>/diff/<other>` and traffic page; credential state only, never header values |
| Discovery coverage gate | `modules/loop/discovery_gate.py` | planner `_queue_intent` refuses exhaustion claims without a complete artifact; `record_discovery_coverage`/`discovery_coverage` tools, `lazy_discovery` CLI |
| Terminal-task lessons | `modules/loop/lessons.py` + `modules/reference_corpus/lessons.py` | `LazyLoopEngine._extract_lessons` at terminal settlement, `off`/`shadow`/`inject` via `loop_intel.lessons`, C2 `/api/loop/task/<id>/lessons` + Lessons tab, `lazy_planner lessons` |
| Worker operator questions | `modules/loop/operator_questions.py` + `modules/agent_signal.py` | worker `ask_operator` queues a question and pauses the intent; C2 `/api/loop/task/<id>/questions[...]` or `lazy_task questions|answer` reopens it, steers the answer and wakes the task. `loop_intel.ask_operator` is the switch; browser hand-offs reuse `browser_sync` cookies without exposing values |
| HAR traffic export | `modules/traffic_recorder.py` (`build_har`, `export_har`) + `modules/lazy_proxy.py::shared_recorder` | `lazy_traffic har-export <path> [--include-secrets]`, C2 `/api/loop/traffic/har`; credential-bearing headers are redacted by default |
| Provider refusal stop | `modules/ai_model.py::is_refusal_stop` | `LlamaCppModel.complete` and `LLMClient._ask_groq` drop `refusal`/`content_filter` replies so the pool fails over instead of treating them as an answer |
| Loop execution guards | `modules/loop/execution_guards.py` (`PollLoopDetector`, `FailLoopDetector`, `SweepLoopDetector`) | worker step observation in `worker_core`; poll repeats, canonical failure repeats and one read-only route returning identical output for distinct inputs settle the intent |
| Skill usage ledger | `modules/loop/skill_usage.py` (SQLite `skill_usage`) | worker `skill` tool records hits/misses; `lazy_skill gaps|usage`, C2 `/api/loop/skill-gaps` + Agents page; metering never fails the call |
| Task outcome baseline | `modules/loop/task_outcome.py` (`outcomes.jsonl`) | persisted at terminal settlement, C2 `/api/loop/task/<id>/outcome` + Overview cards, `lazy_task outcome [--json]`; findings/intents/tokens/skills/lessons |
| Planner wait validation | `modules/loop/planning_wait.py` | `report_planning_wait` requires a reason, same-task in-play intents or evidence-backed blocked facts, and a revisit condition |
| Noise-profile prompt guidance | `modules/loop/noise_governor.py` (`render_profile`, `prompt_block`) | worker system prompt gets low-and-slow scanner flags from `loop_intel.noise_governor`; pacing itself stays in `lazy_proxy` |
| Engine direct-call defaults | `ENGINE_DEFAULT_*` in `lazy_loop` | `LazyLoopEngine.run/orchestrate/run_round/limits` |
| Worker command dispatch | `modules/loop/worker_execution` + `utils.resolve_alias` + `custom_tools.run_custom_tool_line` | `lazy_runner.build_executor` (sudo gated once, in worker gating) |
| Step gate resolution | `modules.chain_registry.step_gate_verdict` | `Chain.resolve` (previews), `ChainRunner._run_step`, gym `chain_preview_lines` |
| Token rendering | `modules.chain_registry.render_text` + `STEP_TOKEN_RE` | runner and registry |
| Positional `apt_chain` classification | `cli/apt_chain_support.resolve_invocation` (`policy=strict` CLI / `lenient` loop) | `do_apt_chain`, `chain_loop.parse_chain_invocation` |
| nmap XML parsing + ServiceInfo | `modules/nmap_fingerprint.py` (defusedxml) | `exploit_chain`, `exploit_advisor`, `ss` command |
| Service alias tables | `modules/service_aliases.py` | `exploit_chain`, `chain_family`, `auto_registry` |
| JSONL append/read in the engine | `_append_jsonl`/`_read_jsonl` in `lazy_loop` | activity, traffic, guard audit, LLM raw log, chat |
| Mediation access in the engine | `mediation_resolve/_telemetry/_intel/_feedback` | every engine call-site (one try/import site) |
| World-model host keys | `core.host_policy.is_world_host` (IP literal or dotted hostname) | `event_consumers._update_world_model_host`, `lazy_bridge.pull_to_world_model`, `lazy_surface_diff.current_snapshots` — chain/task slugs never enter the host map; loop hosts carry an out-of-scope provenance note |
| Unattended privilege downgrade (chain steps) | `modules.chain_runner.ChainRunner._downgrade_privileged` + `modules.verb_capabilities` (`_verb_of` strips `.sh`) | worker gating (`worker_gating._downgrade_privileged`) and chain `_execute` — a `lazynmap.sh` chain step degrades to `nmap -sT` with the `-oA sessions/scan_<host>.nmap` artefact contract instead of aborting |
| Declared finding class | `modules/loop/finding_class.class_for_finding` + `evidence_supports_class` | `FindingService.report` (meta `outcome_class`), `Retester` citation/replay gates (typed evidence required for `reproduced`; non-reproduced pins `level=identified`, `severity_verified=false`), `_derive_finding_class` (word-boundary marks, technique id wins over keywords) |
| Daily-quota LLM breaker (TPD) | `modules.llm_pool.HealthRegistry` (`tpd_trip`, `tpd_cooldown_sec` 4h default) | loop `LlmPool.complete` failure reporting (error text forwarded so 429 TPD wording parks the member for hours, not one backoff tier) |
| Engine event log + worker comms | `modules/loop/event_store.py` (`EventStore`, `shared_store`, `record_outcome`, `fleet_prompt_context`) | OutcomeBus sink `modules/sinks/loop_state.py` (`loop_state` sink, auto `foothold` message on shell success); `build_prompt_context` injects the fenced `Fleet intel` section. Config: orchestrator `worker_comms: {enabled, max_messages, cross_task_only}` |
| `ss` CVE context for LLMs | `modules/ss_cve_context.py` (`build_for_services`, `render_block`, `llm_summary`, `publish_intel`) | `do_ss` auto/manual tails (keyless correlate via `lazy_cve_feed`, fenced output, artefact `sessions/ss_cve_context_<rhost>.json`, intel posted to the worker board). Config: orchestrator `ss_cve: {enabled, max_services, max_cves, llm_summary, llm_model}` |
| C2 decoy mode | `modules/orchestrator_config.decoy_config()` (`DECOY_MODES off\|page\|deny`) | `lazyc2.decoy()` precedence: legacy payload `c2_decoy_mode`/`c2_operator_ip_allowlist` > payload `orchestrator.decoy` > YAML profile `decoy` > fallback `page`; TUI knobs in `cli/orchestrator_assets_tabs.py CONFIG_FIELDS` |
| Target concurrency (parallelism) | `modules/loop_guardrails.TargetLimiter` (`grow_to`, never shrinks) | `LazyLoopEngine.apply_profile` raises `_TARGET_LIMITER` to `max(limits.target_concurrency, worker_parallel_cap)` so workers never serialize behind the 3-target default. Config: orchestrator `limits: {target_concurrency, worker_parallel_cap, workers}` |
| Task status transitions | `modules/loop/task_fsm.py` (`require_transition`/`can_transition`, `InvalidTaskTransition`) | `TaskStore.set_status` enforces the FSM (active `{queued,running,paused}` → anything; terminal `{done,failed,timeout,exhausted,handoff}` → revive/idempotent; terminal→terminal raises); `pause`/`enqueue` return `False` on illegal transitions. Tests: `tests/test_task_fsm.py` |
| C2 operator channels | `modules/c2_channels/registry.py` (`create_channel`/`create_enabled`, payload keys `enable_<name>_c2`) + `core.protocols.C2Channel`/`C2Message` | `telegram`/`discord`/`slack` adapters in `modules/c2_channels/` are transport-only (`send`/`poll`), fail soft without credentials, and never own command execution. Tests: `tests/test_c2_channels.py` |
| Native payload builds | `modules/payload_native.py` (`build_donut_shellcode`/`build_garble`, `PayloadNativeError`) | Schema fields `donut_*`/`garble_*` in `core/payload_schema.py`; CLI `lazypayload_donut`/`lazypayload_garble` (payload_generation) and `exe2donutbin` (postexp, refactored onto the shared builder). Tests: `tests/test_payload_native.py` |
| LazyBox gym dashboard | `modules/lazybox.py` (`catalogue`/`challenge_intel`/`scoreboard`, delegates to `redteam_gym`) + `lazyc2.blueprints.lazybox` (`/lazybox`, `/api/lazybox/*`) | Single registration home `lazyc2.blueprints.register_blueprints(app)` (monolith + factory share it); gym scenario-status probing lives once in `lazybox._scenario_rows` (gym_bp delegates). Tests: `tests/test_lazybox.py` |
| Inter-agent zero-inference memory (LazyHebb) | `modules/lazy_hebb.py` (`LazyHebb`: SQLite FTS5 `spark` + hebbian co-activation edges + `bridge` Dijkstra + private firewall + `| sem:` write-time seeding, `auto_seed_tags` keyword map, Markdown import/export, `sessions/lazy/hebb.sqlite`) | Prompt side: `lazy_loop.build_prompt_context` fenced `hebb_intel` section (config `orchestrator.hebb.{enabled,max_memories}` via `hebb_config()`); write side: `modules/sinks/loop_state.py` -> `remember_outcome`; hive side: `skills.hive_mind.HebbStore` is the default semantic layer of `build_default_hive_memory` (the former vector store removed entirely: unpatched upstream critical CVEs). CLI: `lazyhebb add|spark|bridge|stats|export|import|forget`. Tests: `tests/test_lazy_hebb.py` |
| Command webshell session | `modules/webshell_session.py` (`HttpCmdSession`, `session_for_target`) | GET-param PHP command shells (4http2shell-style) as `alive()`/`run()` channel: `bof_delivery._atomic_session` (last fallback before docker), `atomic_exploit_bridge.interactive_shell` (after php2shell), `lazy_handoff._handoff_worker`. Tests: `tests/test_webshell_session.py` |
| Windows foothold beacon handoff | `modules/lazy_handoff.py` (`_deploy_windows_loader`, `_deploy_windows_loader_winrm`, `_run_chain_prep`, `_compressloader_stale`, WINDOWS_LOADER_KNOB) | Windows shell from auto_pwn/loop/chain: stage-1 CompressLoader delivers stage-2 over WinRM (fetches `loader4.exe` from the plain-HTTP `/s/` stage, ensures the HTTP listener and retries curl/PowerShell), or over VirtIO-FS in WinBox; a stale `loader4.exe` (older than `loader4.c`, no `LZ_PEB_RDGSBASE`/`LZ_ALLOW_VM` marker) is rebuilt, the `AA_SKIP_*` lab flags ride the launch, and the loader/stub resolve the PEB with `rdgsbase`/stack-fingerprint (no `mov gs:[0x60]`). `gen_beacon.sh` encodes `beacon.enc` after the UPX patches so the stub hash matches; the stage-2 dropper breaks away from the WinRM job. Knob `loop_windows_hyperloader` (4-place) probes WHvP isolation afterwards via the `winbox_hyperloader_whvp` atomic spec. Tests: `tests/test_compressloader_handoff.py` |
| C2 masquerade (fake-stack shield) | `core/masquerade_profiles.py` (profile catalogue `tomcat9\|iis85\|nginx125\|generic`, `shape_headers`, `render_raw_response`, `server_ssl_context`) + `lazyc2/extensions/masquerade.py` (`apply_masquerade`, `request_handler_class`, `listener_options`) | Banner deletion is not enough (header order, malformed-request status codes, TLS JA4/JA4S and nmap probes still fingerprint): the C2 answers as a fake outdated stack — wire-level `Server`/`Date` order via the werkzeug request handler, `X-Powered-By` swap, werkzeug default error bodies replaced, profile cipher/ALPN TLS contexts. Config: `modules/orchestrator_config.masquerade_config()` (orchestrator `masquerade: {enabled, profile}`), TUI knobs in `cli/orchestrator_assets_tabs.py CONFIG_FIELDS`. Tests: `tests/test_masquerade_profiles.py` |
| Machine-wide masquerade proxy | `modules/masquerade_proxy.py` (`MasqueradeProxyManager`, `shared_manager`) | Same fake-stack shield for every configured port of the operator endpoint: sinkhole serves `render_raw_response` (tarpit optional) to scanners, operator-allowlisted peers splice to configured backends. CLI: `masquerade status\|profiles\|show\|proxy start\|stop\|status` (`cli/commands/masquerade.py`). Config: orchestrator `masquerade.proxy: {enabled, bind, ports, tls_ports, backends, operator_allowlist, tarpit_ms, read_timeout_sec}`. Tests: `tests/test_masquerade_proxy.py` |
| Behavioral banner double-check | `modules/behavior_id.py` (`probe_service`, `assess_claim`, `annotate_rows`, `render_verdict`) | auto_loop never trusts banners alone: `ss` CVE context annotates each service with a `confirmed\|masked\|contradicted\|unknown` verdict + confidence (observed protocol family, HTTP header order, error-status behavior, TLS traits); `contradicted` marks a possible tarpit/masquerade so the planner avoids the banner-to-CVE shortcut. Consumer: `ss_cve_context.build_for_services` (cfg key `behavior_check`), intel flows to workers via the message board. Config: orchestrator `behavior_check: {enabled, timeout_sec, max_services, probe_tls}`. Tests: `tests/test_behavior_id.py` |
| LazyTaint + secret env isolation | `modules/lazy_taint.py` (`scan_text`, `render_note`) + `core/secret_env.py` (`is_secret_env_name`, `secret_env_names_in`, `scrubbed_environment`) | `modules.loop.boundary.fence_result` prefixes a code-owned `[lazytaint]` warning when tool output carries agent-directed text (instruction override, role spoof, credential lure, exfil, execute-downloaded, hidden comments); `modules.loop.worker_execution._open_shell_session` hands the persistent agent shell a scrubbed environment so a target-induced `env` cannot dump operator keys (payload `loop_scrub_secret_env`, `loop_env_passthrough`). Addon: `lazyaddons/lazyartex.yaml` (`lazyartex` serves ARTEX Ultra on loopback). Tests: `tests/test_lazy_taint.py`, `tests/test_secret_env.py` |
| BloodHound collection + world-model fusion | `modules/bloodhound_ingest.py` (`process_bloodhound_zip`, `ingest_bloodhound_zip`, `ingest_changed_bloodhound_zips`) + `modules/selection/bloodhound.py` | auto_loop proposes `bloodhound <target>` for Windows+creds (`queue_priority=11` keeps it ahead of initial access); the verb snapshots `sessions/*.zip` before/after collection and fuses new/changed archives. CLI and C2 `/upload_zip` share the same parser/fusion: SHA-256-idempotent raw collections under `bloodhound.collections`, deduped `ad:*` graph relations and a target note in `world_model.json`. Tests: `tests/test_bloodhound_ingest.py` |
| Desktop capture BOF pair | `modules/bof_delivery.py` (`desktop_bof_for_client`, `extract_desktop_capture`, `expand_rle_gray`, `gray_to_bmp`, `save_desktop_capture`) + `bofs/desktop_vnc{,_linux}.yaml` | one `LZDESKTOP1 size=WxH scale=N fmt=gray-rle` block per snap: the BOF streams base64(RLE gray8) through the beacon output and the operator side saves `sessions/screenshots/<client>_<ts>_<w>x<h>.bmp`; serve mode is the RFB 3.8 view-only server (Windows: thread + named event; Linux: detached fork + `/tmp/.lzdskvnc.pid`, daemonized stdio). Windows beacon `bof:` now base64-decodes the C2 object and captures BOF output (filtered `[DEBUG]`/`[BOF]`) into a 1 MiB encrypted response; bsb runtime config raises `bof.output_buffer_size` to 262144. CLI `bof_desktop <client> snap\|serve\|stop`; chains `gym_metasploitable_ms2_desktop_vnc` + `gym_winbox_desktop_vnc` (both `scope add` the target first). Tests: `tests/test_bof_desktop.py` |
| Deception alert backbone (possible live intrusion) | `modules/deception_alerts.py` (`emit_alert`, `read_alerts`, `LAYERS honeytoken\|decoy\|tarpit`) | every deception trigger escalates as a possible intrusion in progress: JSONL `sessions/deception_alerts.jsonl` + console + loop worker board (kind `alert`) + operator C2 channels (fail soft); per-(layer, source, peer) cooldown collapses bursts. Config: orchestrator `deception: {enabled, cooldown_sec, notify_channels}`. Tests: `tests/test_deception_layers.py` |
| Honeytokens (capa 1 tripwires) | `modules/honeytokens.py` (`plant`, `planted_tokens`, `remove`, `HoneyWatcher`, `shared_watcher`) | fake secrets (legacy AWS keys, stale kubeconfig pointing at our decoy, deploy SSH key, backup credentials sheet, deprecated .env) planted never-overwriting, mode 0600, deterministic content; watchdog open/modify events escalate `critical` honeytoken alerts; `remove` keeps hash-mismatched files (intruder artefact) and reports them. CLI: `honeytokens plan\|plant\|list\|watch start\|stop\|alerts\|remove` (`cli/commands/deception.py`). Config: orchestrator `honeytokens: {enabled, kinds, root, watch}` |
| Decoy API + tarpit maze (capas 2/3) | `modules/decoy_api.py` (`api_response`, `match`) + `modules/tarpit_maze.py` (`page_html`, `maze_response`, `is_maze_path`) | masquerade proxy sinkholes answer scanner requests with plausible fake-API JSON (users/tokens/services, stable per path) then the endless `/intranet` maze (hash-derived pages, every page links deeper) — burns agent time/context; every serve lands in `sessions/masquerade_hits.jsonl` + a `decoy`/`tarpit` alert. Flask decoy gains mode `maze` (`DECOY_MODES off\|page\|deny\|maze`). Config: orchestrator `masquerade.proxy.decoy_api: {enabled, latency_ms}` + `masquerade.proxy.tarpit_maze: {enabled, links_per_page, page_delay_ms}`. Tests: `tests/test_deception_layers.py` + `tests/test_masquerade_proxy.py::DeceptionWiringSpec` |
| Anti-analysis knobs (beacon + loader) | `payload.json` `anti_analysis` (`skip_debugger\|skip_bios\|skip_uptime\|skip_ram\|pre_stage_jitter_sec\|bios_blacklist\|allow_vm_build\|lab_insecure_tls`) | single configuration home for the beacon stub and CompressLoader checks: the `beacon` addon build reads the section and exports `AA_SKIP_*`/`AA_JITTER_SLEEP`/`AA_BIOS_TOKENS_C` into `gen_beacon.sh` (caller env wins over payload), the AA_SKIP_* checks stay runtime-tunable per-run (`set AA_SKIP_BIOS=1&& loader4.exe ...`), `pre_stage_jitter_sec` defaults to 0 (a sleeping stub before the stage fetch is a free kill window for endpoint engines) and `bios_blacklist` extends the vendor token list (`VMWARE,VBOX,XEN,QEMU,INNOTEK`). **The VM escape is compile-time only**: `allow_vm_build` renders `-DLZ_ALLOW_VM` (no env/registry knob ships in engagement binaries); `lab_insecure_tls` renders `-DLZ_LAB_INSECURE_TLS` which keeps the lab self-signed CA working while pinning the floor at TLS 1.2. Windows stubs fetch the stage over **WinHttp** and verify its SHA-256 against the digest embedded at build time (`{stage_sha256}`); mismatch fails closed without executing. Stage-cap contract (64 MB) lives once in `modules/stub_template_sync.py` (`synchronize()` runs before every build, anti-regression tests in `tests/test_stage_cap_contract.py`). Windows stubs never regress to WinInet (WinInet is unsupported in session 0: WinRM/WMI delivery silently fails). Loader homes: `external/.exploit/beacon/gen_beacon.sh` (stub heredoc) + `external/.exploit/CompressLoader/loader4.c`; template snapshot `sessions/implant/stub.c` carries `{lhost}`/`{lport}`/`{stage_sha256}` placeholders and is re-rendered by `modules/c2_builder._render_template` (regex `{word}` — `${...}` shell text passes through untouched). The Go implant carries the same discipline: `implant_crypt.go` verifies the C2 SPKI pin from `{c2_cert_sha256}` (empty = lab TOFU) on top of the HMAC-signed wire. |
| Lab artefact provisioning (all labs/gyms) | `modules/lab_artifacts.py` (`load_specs`, `provision`, `root_for`, `summarize`) + `config/lab_artifacts.yaml` | one downloader for every lab that needs files the repo does not ship: `lab_runtime.start` and `ad_training_lab.start` fetch YAML- (or payload `lab_artifacts`-) declared artefacts before boot, HTTPS-only, byte-capped, SHA-256 verified when declared, archive extraction refusing traversal/links, atomic placement, idempotent skip. Docker scenarios still `docker pull` and WinBox still bootstraps upstream; this covers VirtualBox disks/ISOs/provision scripts (e.g. `ad-training-lab`). Tests: `tests/test_lab_artifacts.py` |
| GitHub AD-lab VirtualBox compatibility | `modules/virtualbox_migrations.py` (`CompatContext`, `build_migrations`, `apply_migrations`, `prepare`, `render_*`) | maps the seven-machine Ludus/Proxmox inventory to a two-machine VirtualBox profile (DC01 `192.168.56.10` + WS1 `192.168.56.50`, avoiding the host-only DHCP server on `.100`) and patches before boot: LUDUS/Ansible inventory, WS1 autounattend answer ISO, in-guest domain-join/WinRM/autologon/service script, VM definition, and install-media eject. `ad_training_lab.start` runs it automatically; `lab compat ad-training-lab` prints the report. Tests: `tests/test_virtualbox_migrations.py` |
| Tool resolution across model transports | `modules/tool_runtime.py` (`ToolSpec`, `ToolRegistry`, `model_tools`, `ToolSnapshot.execute`) | Native function calling (`modules/agent_runner.py`, `skills/lazyown_llm.py`), the JSON text protocol (`modules/loop/tool_protocol.py`), ReAct text and the MCP agent bridge (`modules/mcp_agent_bridge.py`) normalize into one `ToolCall` and settle through one boundary: argument decoding/coercion/defaults, output normalization and bounding, failures as model-facing content. The per-model policy chooses the native or text transport, hides unavailable tools and the tools a Code Mode program makes redundant, and keeps `direct` tools advertised. Tests: `tests/test_tool_runtime.py` |

Retired as dead code (zero production callers, verified): `send_worker_message`,
`pause_intent`/`resume_intent`, `set_node_state`/`set_node_meta`,
`AssetGraph.untested`, the `modules/asset_graph.py` dual-graph class layer
(`coverage_for` stays), `render_text_token_braces`, `token_keys`,
`ALL_STRATEGIES`, `CommandChain.chain`, `missing_prerequisites`,
`tried_count`, `compute_killchain` (+ `tests/test_killchain.py`),
`ExploitResult`, `ExploitChain.rport/lhost/lport`, `_parse_nmap_text`,
`EngineMediator.reason`/`ReasoningPort`, chain-runner `VERDICT_INFERRED` copy.
The MCP `auto_loop` wrapper now routes through `run_loop_command` so MCP runs
get the full gate set. `chain list` (exploit) keeps its own table by design
(filter + description column); `apt_chain list` keeps the ok-column table.

### `modules/killchain.py` — Single Source of Truth for Kill-Chain (NEW v3)

**Contract:** ``KillChain`` is the canonical authority for kill-chain data — phases,
progress, mapping, and atomic updates. Every display surface imports from here.
No other file defines its own phases. See ``CLAUDE.md`` Sections 16 and 16.1.

**Transport:** state is read/written only via ``modules/world_model`` (transparent
decrypt of the ``world_model.json.encrypted`` sibling). Beacon history is owned by
``modules/beacon_history.py``. Exposed over HTTP at ``/api/killchain`` and
``/api/beacon_results/<client_id>``. C2 decrypts on boot and re-encrypts on exit.

### `modules/chain_approval.py` — C2 human-in-the-loop approval gate (v4)

**Contract:** LazyOwn intercept doctrine, adapted. `PendingStore` holds pending
`confirm`-step requests in `sessions/chain_pending.json` (id, chain, step_id,
command + SHA-256 fingerprint, deadline, status pending/approved/denied/expired)
and appends every transition to the audit trail `sessions/chain_audit.jsonl`.
`build_c2_approver` routes a confirm step to that pending list and polls
failure-closed: deadline expiry (swept by `expire_stale`) or any store error
votes deny.

**Backend selection:** `LAZYOWN_APPROVAL_BACKEND=c2` routes confirm steps to the
C2 pending list; the default keeps the interactive CLI approver, and
`LAZYOWN_APPROVAL_TIMEOUT` bounds the window (300s default).

**Surfaces:** CLI `apt_chain approvals [list|approve|deny] [id]`, C2
`GET /api/chain_approvals[?status=pending]` and
`POST /api/chain_approvals/<16-hex-id>/decide` (`decision: approve|deny`,
`decided_by=c2`). Unknown or already-decided ids answer 404; malformed ids and
verdicts answer 400. **Tests:** `tests/test_chain_approval_c2.py` (15 tests).

### `modules/failure_verdict.py` + `modules/lazy_fallback.py` — LazyAdaptive (rebranded from ARES)

**Contract:** every failed step (chain, retry, loop) classifies into one
typed verdict (`modules/failure_verdict`: lockout/scope/auth/permission/
tool_missing/timeout/network -> abort/skip/retry/fallback over captured
output, never I/O). Fallback-eligible failures then ask
`modules/lazy_fallback.AdaptiveFallbackArbiter` for the next untried
alternative in `FALLBACK_GRAPH` over the Atomic technique catalogue
(`exploits/*.yaml`), gated on observed services (FactStore) and
credentials — unknown evidence fails closed; a lockout verdict never
gets an alternative.

**Surfaces:** `apt_chain ... --adaptive` arms the replanner (implies
`--continue`); `--adaptive --replan` composes both replanners
(`compose_replanners`); `chain_loop` (autonomous loop chain steps) always
carries it. Every rendered failed step shows `classified <class> ->
<action>`. CLI inspector: `lazy_adaptive [graph]`, lazyaddon
`lazyaddons/lazy_adaptive_addon.yaml` (trigger-only over the built-in).

### `modules/lazy_blindspot.py` + `modules/lazy_deviations.py` — Loop self-awareness (rebranded from sapper-v2)

**Contracts:** blindspot review and planned-versus-actual deviations,
both mined from N1nEmAn/sapper-v2 and reimplemented LazyOwn-native
(one file per contract, injected I/O, no import cycles).

- `modules/lazy_blindspot.py` — one LLM pass over the task goal plus
  bounded graph context (untrusted-data fenced) that asks what the
  campaign is overlooking; every finding becomes a
  `[blindspot/<risk>]` hint through the same `add_hint` path
  `lazy_hint` uses. Gated by payload flag `loop_blindspot_enabled`
  (default off); the loop reviews at most once every
  `BLINDSPOT_ROUND_INTERVAL` rounds and only when the planner proposed
  nothing new. Surfaces: `lazy_blindspot [--task T]`,
  `LazyLoopEngine.blindspot_review(task_id)`.
  Tests: `tests/test_lazy_blindspot.py`.
- `modules/lazy_deviations.py` — append-only
  `sessions/lazy/deviations.jsonl` ledger with
  `DeviationLedger.record/list/render_markdown`. Writers: the loop
  sanitizer (`Worker._sanitize_step`, scope `loop:<task_id>`) and the
  `apt_chain` replanner (`ChainRunner._record_replan_deviations`,
  scope `chain:<name>:<run_id>`); readers: `lazy_deviations [scope]
  [--limit N] [--md]` and `LazyLoopEngine._handover_deviations`
  (successor playbook section). Never raises on I/O; repeats collapse;
  file capped at 500 rows.
  Tests: `tests/test_lazy_deviations.py`.

**Companion lazyaddon:** `lazyaddons/lazygraph.yaml` registers the
upstream fact-graph CLI as `lazygraph` (shared param `graph_store`
declared once in `params/operator.yaml`).

### `modules/lazy_commander.py` — Fleet commander (rebranded from sapper-v2)

**Contract:** slot-clock allocation of work slices across live loop
tasks (sapper's field commander, LazyOwn-native, injected I/O, no
import cycles). Each slice: read the board (`list_tasks` shape), one
fenced-UNTRUSTED LLM pass choosing `work|hire|fire|stop`, then
least-worked-first fallback (fewest slices spent, stalest first) when
the model is unavailable, errors or returns garbage; explicit
`accepted:false` counts toward a `COMMANDER_NOOP_LIMIT` no-op streak.
`hire` runs a slice with `COMMANDER_HIRE_WORKERS`; `fire` pauses the
target out of the pool for the rest of the round. Ends on deadline,
slice cap, empty board, all-paused pool or stop. Never edits goals,
scope or tasks. Surfaces: `lazy_commander [--minutes N] [--slices N]
[--workers N]`, `LazyCommander(board_fn, complete_fn, work_fn,
pause_fn, clock, sleep)`. Tests: `tests/test_lazy_commander.py`.

### `modules/loop/` — Loop substrate contracts (upstream-loop parity, v6)

One SQLite WAL file (`sessions/db/loop_state.db`, gitignored) and five
one-contract modules the god class delegates to (composition over
inflating `lazy_loop.py`). Config precedence everywhere: module
fallback < YAML profile < payload `orchestrator.<section>`.

- `modules/loop/state_db.py` — `connect`/`thread_connection` helpers
  over the shared WAL database. Tests: `tests/test_loop_leases.py`.
- `modules/loop/leases.py` — `LeaseStore` claim leases keyed by
  `(task_id, node_id)`: CAS claim under `BEGIN IMMEDIATE`, heartbeat,
  settle (a settled intent never re-claims), release, sweep of dead
  claims back to pending. `ExplorationGraph.compare_and_claim`
  acquires the lease before the flock-persist; `set_state` settles or
  releases on terminal/requeue transitions; `Budget.record_toolcall`
  heartbeats the claim; the engine run loop sweeps expired leases each
  round (`_sweep_leases`). Config: `leases: {enabled, ttl_sec,
  heartbeat_sec}`. Tests: `tests/test_loop_leases.py`,
  `tests/test_loop_leases_integration.py`.
- `modules/loop/tokens.py` — `TokenLedger` (estimated token spend per
  task/intent; `llm_pool.register_usage_sink` feeds it from every
  completion) + `TerminationPolicy` with the `save_tokens`/`try_hard`
  termination modes and a wrap-up reserve. `save_tokens` wraps the
  loop up cleanly when the spend cap is reached (abort cause
  `token_budget`, terminal auto_pwn fallback skipped); `try_hard`
  degrades to the deterministic layer only (planner stops emitting LLM
  intents). Config: `termination: {mode, max_tokens_per_task,
  max_tokens_per_intent, wrapup_reserve_pct, wrapup_reserve_tokens}`.
  Tests: `tests/test_loop_tokens.py`,
  `tests/test_loop_termination.py`.
- `modules/loop/boundary.py` — Untrusted-data boundary with per-instance
  nonce marker pairs (`fence`), the fixed code-owned rule text
  (`code_tail`), tamper detection (`check_leakage`) and the short
  per-tool-result variant (`fence_result`). Applied to
  `build_prompt_context`, `judge_command`, the agent system/launch
  prompts and every `agent_runner` tool result. Config: `boundary:
  {enabled}`. Tests: `tests/test_loop_boundary.py`,
  `tests/test_loop_citation_judge.py`.
- `modules/loop/evidence.py` — Verbatim citation verification:
  `verbatim_contains`, `extract_quote`, `CitationService.verify/replay/
  annotate`. Findings carry an extracted `quote` in meta;
  `Retester._citation_verdict` returns `reproduced` with zero
  executions when the quote binds to fresh captured output, before any
  replay. Config: `evidence: {citation_enabled, citation_max_age_sec,
  replay_enabled}`. Tests: `tests/test_loop_evidence.py`,
  `tests/test_loop_citation_judge.py`.
- `modules/loop/planner_bridge.py` — Single planner pipeline: the
  technique planner's ranked `PlanCandidate` steps convert into intent
  summaries and feed the loop `Planner._candidates()` (deduped against
  existing intents). Config: `planner: {bridge_enabled}`. Tests:
  `tests/test_loop_planner_bridge.py`.

### `cli/tips_engine.py` — Unified post-command tips engine

**Contract:** Coordinate all suggestion surfaces (kill-chain hints, protips,
curiosity, autosuggest, ELO/VRI rewards) into ONE postcmd hook. Replaces the
five fragmented hooks that previously competed for operator attention.

**Key types:**
- `TipsConfig` — Centralised config (paths, tables, thresholds, tip registries)
- `EngagementState` — Persisted cross-session metrics (ELO, badges, commands_seen)
- `TipsEngine` — Coordination engine. Constructor injects config + autosuggest handle.

**Usage:** `TipsEngine(config, autosuggest_engine).render(cmd, phase)`

**Tests:** `tests/test_tips_engine.py` (49 tests, 6 mutation-killed)

### `cli/auto_crypto.py` — Automatic session data encryption

**Contract:** Encrypt sensitive session files on app close and decrypt on authenticated
startup. Uses PBKDF2HMAC + Fernet (same as lazyenc.py). Never blocks the shell.

**Key types:**
- `AutoCryptoConfig` — protect_globs, sessions_dir, password_provider, auto_enabled
- `AutoCryptoEngine` — encrypt_session(), decrypt_session(), is_encrypted property

**Usage:** `engine.encrypt_session()` on exit, `engine.decrypt_session()` on startup

**Tests:** `tests/test_auto_crypto.py` (7 tests, 2 mutation-killed)

### `cli/reactive_hints.py` — Expanded kill-chain adjacency tables

**Contract:** `_KILL_CHAIN_NEXT` and `_PHASE_PRIORITY` now cover 60+ commands (was 20).
Missing commands added: auto_pwn, chain, hunt, nuclei, lazynuclei, yara_scan,
playbook_generate, playbook_run, campaign, collab_join, dashboard, encrypt, decrypt.

### `cli/protips.py` — Expanded tip registry with 6 categories

**Categories:** privesc, ai, ops, ecosystem, automation, security, collab, discovery.
New tips surface: auto_pwn, chain, hunt, nuclei, playbook_generate, encrypt, decrypt,
yara_scan, yara_marketplace, campaign, collab_join, dashboard, marketplace config,
nuclei_marketplace, palette.

### `cli/engagement_hooks.py` — Badges and expanded ELO coverage

**Badges awarded:** arsenal_master (100 commands), arsenal_legend (250), arsenal_god (500),
deep_recon (50/session), hacker_rank (3000 ELO), elite_rank (5000 ELO),
first_blood (5 commands), kill_chain_master (6 phases).

**ELO bonuses added:** auto_pwn (+30), chain (+20), hunt (+25), nuclei (+18),
yara_scan (+15), playbook_run (+15), playbook_generate (+12), collab_join (+8),
campaign (+10), encrypt/decrypt (+12), lazynuclei (+15), dashboard/marketplace (+5).

### `cli/recommendation_signals.py` — PlaybookSignal integration

**Contract:** New `PlaybookSignal` adapts `AptPlaybookEngine.list_playbooks()` into
concrete `Proposal` objects. Registered in `build_default_engine()` after the recon
signal, before the kill-chain fallback.

### `cli/commands/marketplace.py` — YARA + Nuclei marketplace

**New commands:** `yara_marketplace list|search|install|info|update|download-community`
and `nuclei_marketplace list|search|install|info|update [--severity <level>] [--cve <id>]`.
Both follow the same pattern as the existing addon marketplace.

### `lazyown.py` — Wiring (single unified hook + auto-crypto)

**Changes:**
1. Import `TipsEngine`, `AutoCryptoEngine`, `AutoCryptoConfig` at module level.
2. Initialise `self._tips_engine` and `self._auto_crypto` in `__init__`.
3. Register ONE postcmd hook: `self._unified_tips_hook` (replaces 5 hooks).
4. Register `atexit` handler for `self._run_auto_encrypt`.
5. `_run_auto_decrypt()` called at startup (after login).
6. `self._autosuggest` wired into tips_engine via `_tips_engine._autosuggest`.
7. Keep `_refresh_autosuggest` and `_read_recent_commands_for_autosuggest` for
   `do_next` and chain command compatibility.

### `modules/winbox_gym.py` — WinBox lab (v5 — self-healing isolated Windows gym)

**Contract:** WinBox (https://github.com/totekuh/winbox) is the second Red
Team Gym scenario (`scenario: winbox`): an isolated headless Windows VM
(Server Core 2022/2025, Win11, Win10) driven through QEMU/libvirt from the
operator host. The module is the single control plane: gym catalogue
(`playbooks/gym_winbox.yaml` index ↔ `exploits/winbox_*.yaml` ↔
`chains/gym_winbox_*.yaml`), safe CLI adapter (allowlisted actions,
`subprocess` list-form, `sessions/winbox/` transcripts) and readiness
gating (guidance-only when the binary or prerequisites are missing).

- CLI: `winbox status|up|down|exec|tools|eventlogs|net|av|applocker|snapshot|resolve|gym`
  (`cli/commands/winbox_gym.py`). `winbox up` / `winbox setup` are the
  FULL idempotent bootstrap (upstream repo clone+pip, `sudo -n apt-get`
  prereqs via `ensure_prereqs`, `winbox iso download`, `winbox setup -y`
  via `ensure_lab_ready`, boot, rhost bind) — gym start for a winbox
  challenge runs the same bootstrap then auto-launches the chain.
  Destructive actions require `-y` (`destroy` is allowlisted).
- Self-healing bootstrap (`ensure_lab_ready`): every stage emits live
  progress through a `notify` callback and long stages stream their child
  output through a pty (`sessions/winbox/*.log` keeps the transcript with
  ANSI intact). Step order: install → prereqs → snapshot gate → iso →
  setup → recovery → up → provision gating → resolve.
- Mid-install recovery: when `winbox setup` exits on an in-flight
  install (false/real timeout), the module waits for the guest to shut
  down (grace 3600s), then completes winbox phases 2-4 (offline
  virt-customize injection, boot-for-provisioning with WinFsp/virtiofs
  in-guest install, nwfilter, `clean` snapshot) by calling the upstream
  installer internals with the process locale forced to C. A substantial
  disk (≥ 4GB) with no `clean` snapshot triggers the same completion; a
  tiny/absent disk falls back to `winbox destroy -y` + one full rebuild,
  loudly. Nothing is ever silently skipped: every stage records ok/fail
  in the returned `stages` map and the CLI prints the stage table.
- Post-provisioning invariant: after the VM is up, a Z: probe
  (`if exist Z:\` via guest agent) runs unconditionally; a missing drive
  triggers one idempotent `winbox provision` re-run and a re-probe; a
  persistent failure is a loud stage failure.
- Locale hardening: all winbox/virsh children run with `LANG=C LC_ALL=C`
  (`safe_subprocess_run` gained `extra_env`), and VM state strings are
  normalized through `_canonical_state` (English + Spanish aliases),
  so no state gate depends on shell locale.
- Gym: `gyms/winbox_*.yaml` (4 challenges), matrix via
  `modules/gym_winbox_runner.py` reusing `gym_matrix_runner`/`ctf_capture`
  with the catalogue injected as a parameter (Metasploitable 2 stays the default).
- APT chain: `chains/apt_winbox_windows.yaml` — Windows golden path
  (scan → SMB/RDP mapping → exploit sweep → SYSTEM exec → posture →
  LockBit playbook emulation → event-log evidence → snapshot).
- MCP: 9 `lazyown_winbox_*` tools; agents can also attach the upstream
  `winbox mcp` server (97 research tools) directly.
- Skill: `skills/winbox/SKILL.md`. Lazyaddon: `lazyaddons/winbox_addon.yaml`
  (trigger-only registration; the shell command is the built-in CommandSet).

### `modules/ad_gym.py` — AD lab gym (v1 — disposable Docker Samba DC)

**Contract:** the `ad-lab` scenario is a single `nowsci/samba-domain`
container (Kerberos 88, LDAP 389, SMB 445, Kpasswd 749): boots in ~90s,
destroyed with `lab stop ad-lab`. `LAB_SCENARIOS["ad-lab"]` carries env
(DOMAIN `lazylab.local`, documented fixture password constants in
`lab_runtime`) and `privileged: true` (Samba sysvol ACL provisioning
denies it otherwise); `start()` forwards `env`/`privileged` generically
and `_ensure_ad_lab` idempotently creates the `svc_sql` SPN fixture.
No ports are published: attacks go to the container IP on the Docker
bridge.

- Catalogue mirrors `metasploitable_gym`: `playbooks/gym_ad_lab.yaml`
  index ↔ `exploits/ad_lab_*.yaml` ↔ `chains/gym_ad_lab_*.yaml`
  (5 vectors: LDAP enum, SMB shares, RID cycling, SAMR null-session
  enum, default-cred validation), golden path `chains/apt_ad_lab.yaml`.
  `gym start ad_lab_apt` auto-launches the chain with the container IP
  (auto-launch now covers every docker scenario with a chain, not just
  winbox).
- Evidence: `ctf_capture` gained `kerberos_ticket` (masked),
  `domain_enum` (LDAP/SAMR/RID) and `smb_shares` checkers.
- Lab fixture note: impacket `KRB_AP_ERR_INAPP_CKSUM` makes TGS-roasting
  unavailable against this Samba KDC build, so the kerberoast vector was
  replaced by the null-session SAMR enum that the lab does expose.

### `modules/lazy_creds.py` + `modules/lazy_oob.py` — awesome-redteam adoption (v1)

**lazycreds:** default-credential knowledge base
(`modules/data/default_creds.csv`, ~3.4k vendor/user/pass triples from
the open DefaultCreds-Cheat-Sheet, MIT, via threekiii/awesome-redteam).
Pure file reads: `search`, `candidates` (frequency-ranked spray list),
`export_pairs` (user:pass file for sprayers). Shell: `lazycreds <query> |
--top <n> | --export <file>`.

**lazyoob:** local HTTP callback canary for blind SSRF/RCE: binds to
`lhost` (payload.json) with token paths `/oob/<token>`, records hits in
memory + `sessions/oob_hits.jsonl`, never parses or proxies anything.
Shell: `lazyoob start|url|hits|stop`.

**Playbook:** `playbooks/web_exploitation_awesome.yaml` — 40x-bypass
(headers, verbs, path normalisation, proxy confusion) and SQLi
(error/boolean/time-based) technique steps distilled from the same
collection.

### `modules/browser_sync.py` + `browser_sync_extension/` — real browser session into the proxy (v1)

**Contract:** the Chrome/Brave MV3 extension
(`browser_sync_extension/`, loaded unpacked) pushes the full cookie
store plus fingerprint headers (User-Agent, languages, Sec-CH-UA
client hints) to a loopback, token-authenticated receiver
(`browser_sync_port`, default 8898; token via `browsersync token`).
`apply_identity_headers(host, headers, body)` then blends the matching
cookies and fingerprint into every request the recorder proxy
(`modules/lazy_proxy`) forwards — auto_loop, apt_chain, auto_pwn and
anything routed through it — so proxied traffic reuses the operator's
genuine browser session (no bot fingerprint, no logged-out walls).
Burp-style Match and Replace rules live in
`sessions/browser_sync/rules.json` (`header_replace | header_add |
header_set | header_remove | body_replace`). Artefacts:
`sessions/browser_sync/{profile.json,cookies.jar,token}`. Payload
keys: `browser_sync_enabled` (receiver autostart with the loop),
`browser_sync_port`, `browser_sync_inject` (default True).

**Surfaces:** CLI `browsersync start|stop|status|token|reset-token|show
[domain] [--full]|jar|rules|test|clear` (`cli/commands/browser_sync.py`,
autostart via `modules/lazy_runner._start_browser_sync`). Never raises
on I/O; a broken sync degrades to anonymous traffic. Tests:
`tests/test_browser_sync.py` (15).

**Framework inheritance:** `browser_sync.apply_identity_to_url(url,
headers, body)` is the shared entry point for any requests-based module
(the lazy burp fuzzer `modules/lazyown_bprfuzzer.py` injects it in its
proxy handler and `send_request`). `browser_sync.ensure_wiring()`
starts the receiver, the recorder proxy and applies the proxy env, so
every `run_command` subprocess (curl in `auto_loop`, `apt_chain` steps
via `ChainRunner.run`) and every in-process `requests` call inherits
the routing and the synced identity. Disabled under pytest through
`tests/conftest.py` (`WIRING_ENABLED`); tests: `tests/test_browser_sync.py`
+ `tests/test_bprfuzzer_identity.py` (23).

## Swarm + hardening contracts (Phases 5-7)

| Concern | Single home | Delegating surfaces |
|---------|-------------|---------------------|
| Swarm claims/leases (flag-gated) | `modules/loop/swarm.py` (`swarm_claims` SQLite table, `claim/claim_next/heartbeat/reap`, `eligible_intents/claim_eligible`) | `Frontier.pending` filters by fact eligibility when swarm enabled; `intent_eligibility` fails closed on matcher errors; facts carry TTL/retraction; `lazy_ledger.key_from_command` family dedupe; `enabled()` default false. Tests: `tests/test_loop_swarm_claims.py`, `tests/test_loop_swarm_eligibility.py`, `tests/test_code_review_hardening.py` |
| Swarm roles + affinity ordering | `modules/loop/swarm_roles.py` (`role_for_agent`, `min_model_b_for`, `order_for_role`) | `task_llm_chain(role=...)`, `LlmPool.complete(role=...)`; explicit `size_b`/`params_b`, configurable `unknown_size_policy` (`allow|infer|deny`), `high_risk` verifier floor; conformance affinity + `verb_index` BM25. Tests: `tests/test_loop_swarm_roles.py`, `_integration.py`, `tests/test_swarm_hardening.py` |
| Per-server LLM slot semaphore | `modules/loop/llm_pool.py` (`LlmPool.slot`, `_server_slot_count` from `/props`/`/slots`) | `complete()` holds slot only around local model call. Tests: `tests/test_llm_pool_slots.py` |
| Swarm backpressure | `modules/loop/swarm_backpressure.py` (server `/slots` + scheduler stats) | `worker_core._llm_ready`, `engine_tasks.admission_check`; serving presets `docs/swarm-serving.md` + `config/orchestrator.yaml` `swarm`. Tests: `tests/test_loop_swarm_backpressure.py`, `tests/test_swarm_serving_docs.py` |
| Risk hard budget + phase pacing | `modules/loop/risk_budget.py` (`blocks_dispatch`, `phase_pacing`, phase cooldown/dwell maps) | planner dispatch, worker and chain pacing; two counters: decaying bucket (`limit`) for pacing plus cumulative no-decay ledger (`campaign_limit`) for total campaign exposure; tests `tests/test_risk_budget_hard_pacing.py`, `tests/test_swarm_hardening.py` |
| Falsifier distinct challenger | `modules/loop/falsifier.py` (`challenger_review` excludes planner model/member) | retester/finding service; tests `tests/test_falsifier_distinct_challenger.py` |
| Manual provenance registration | `modules/execution_integrity.py` (`record_manual_execution`) + `cli/commands/lazy_scan.py` (`lazy_scan register`/`--trust-manual`) | FactStore provenance admits attested artifacts; tests `tests/test_manual_provenance.py` |
| Shared queue ack | `core/queue_ack.py` (`ack_index`/`remove_acked`, id support) | `lazyc2/beacons/store.py`, `modules/lazybeacon_server.py`; tests `tests/test_queue_ack_shared.py` |
| Spawn session isolation | `start_new_session=True` in execution/daemon/relay spawn sites | `core/process.py`, `command_executor.py`, `bitm_engine.py`, ...; tests `tests/test_spawn_new_session.py` |
| Public headless-unsafe API | `modules/verb_policy.py` (`HEADLESS_UNSAFE_VERBS`, `headless_unsafe_reason`) | `modules/loop/command_surface.py`; tests `tests/test_verb_policy_public.py` |
| Planner scenario priors | `modules/apt_distil/prompt.py::scenario_block` + `modules/loop/passive_signals.py::scenario_prior_block` | `planner_core` `_passive_block`; tests `tests/test_planner_scenario_priors.py` |
| Benchmark baseline | `config/apt_emulation_matrix.yaml` (`local_14b` + `local_30b_moe` `--n-cpu-moe`) | docs `docs/apt-emulation-benchmark.md`; tests `tests/test_benchmark_baseline_presets.py` |
| Plan-contract backchaining | `modules/loop/plan_contract.py` (`gate_intent`, `verify_effects`, `replan_hint`) | planner/worker; tests `tests/test_plan_contract_backchain.py` |
| Foothold-to-beacon handoff policy | `modules/orchestrator_config.py::handoff_config` (`enabled`, `on_live_beacon: new_id|reuse|skip`, `rounds`) + `modules/lazy_handoff.py` | `CONFIG_FIELDS` (`orchestrator.handoff.*`), `config/orchestrator.yaml` profile `handoff`; live beacon defaults to a fresh client id and strict per-id check-in waits; tests `tests/test_lazy_handoff.py`, `tests/test_loop_handoff_liveness.py`, `tests/test_review_hardening.py` |
| Local llama.cpp priority | `modules/loop/llm_pool.py::prefer_llamacpp` | `LlmPool.members/complete`, `task_llm_chain`, `swarm_roles.order_for_role`, `planner_core._planner_model`, `worker_lazymode._codegen_members/_codegen_capable_members`, `model_trust.filter_members`; tests `tests/test_llama_prefer.py`, `tests/test_loop_lazymode_size.py` |
| Local-first failover policy | `modules/llm_failover_policy.py` (`failover: cloud|deterministic|none`, `filter_chain`) | `modules/loop/llm_pool.py`, `modules/llm_pool.py`, `modules/llm_orchestrator.py`; `deterministic`/`none` never send prompts to cloud, local outage degrades to deterministic roles; config `orchestrator.local_llm.failover`; tests `tests/test_swarm_hardening.py` |
| Unified loop pause diagnostic | `modules/loop/pause_reason.py` (`current_pause`) | `engine_core` emits one `engine/pause_reason` line when idle: operator pause, risk budget, backpressure, fact gate; tests `tests/test_swarm_hardening.py` |
| Unverified credential probing | `modules/credential_probe.py` (`validate_credentials`, SSH/SMB/WinRM/FTP probes with secrets out of argv) | `cli/commands/mcp_bridge.py::do_auto_populate` tests unverified `credentials.txt` pairs before adopting start creds and marks accepted world-model creds confirmed; active `start_user`/`start_pass` precedes legacy payload duplicates in `core/credential_source.py`; per-account attempt budget defaults to 1, `lockout_threshold` caps below lockout, jitter config, observed lockout parks account + signals shared spray limiter; tests `tests/test_credential_probe.py`, `tests/test_credential_source.py`, `tests/test_swarm_hardening.py` |
| Canonical BloodHound command | `modules/bloodhound_command.py` (`build_command`, `repair_command`) | `cli/commands/scan.py::do_bloodhound`, `sdk/facade.py::sh`/`recon.bloodhound`, `modules/loop/command_sanitize.py::repair_worker_command`; repairs empty-password `-p $(...)` raw commands and wrong domains from payload/credential source; tests `tests/test_bloodhound_command.py`, `tests/test_bloodhound_ingest.py` |
| Multi-process state + ARTEX Ultra addon | `modules/loop/risk_budget.py`, `modules/loop/falsifier.py`, `modules/execution_integrity.py`, `modules/local_llm_gate.py`, `modules/loop/llm_scheduler.py`, `modules/external_service.py` | Per-server LLM gates/schedulers; SQLite append-only risk/quarantine; O_APPEND rotating redacted provenance ledger; strict eligibility/challenger/pacing; `artex_ultra` addon with config in `orchestrator.external_agents` and `/loop`. Tests: `tests/test_code_review_hardening.py`. |
| Editable auto-loop prompts | `config/loop_prompts.yaml`, `modules/loop/prompt_doc.py`, `modules/loop/loop_prompts.py`, `modules/loop/prompt_store.py` | YAML document is the source of truth for every auto-loop prompt (harness, wrap-ups, planner, judge, challenger, worker agentic/text-tool/code-mode, triggered, dreamer, triage, reporter, blindspot, NoA, roles, tails), with mtime reload, validated `{{Variable}}` overrides, immutable version history (`sessions/lazy/prompt_versions.jsonl`) and outcome manifests (`task_outcome.prompts`); `/loop/prompts` + `/api/loop/prompts` (`catalog`, preview, set/clear, `/versions`, restore) and lazy_orchestrator Prompts tab edit the same store. Tests: `tests/test_loop_prompt_admin.py`, `tests/test_loop_prompt_document.py`. |
| Editable beacon loop actions | `config/beacon_loop.yaml`, `modules/beacon_loop_actions.py` | YAML document is the source of truth for the beacon_loop playbook ladder (per-platform phase action lists `awareness|discovery|privesc|docker_escape|exfil|persistence` + goal-gate keywords), with mtime cache, metacharacter/forbidden-token validation on writes and capability-prefix quoting. `modules/beacon_loop.py` derives `playbook_ladder`/`heuristic_plan`/allowlisted shell probes from it (built-in constants stay as fail-closed fallback); admin surfaces: lazy_orchestrator **Beacon loop** tab (`cli/orchestrator_assets_beacon.py`) and Flask `/loop/configurator` (`beacon_loop` key in snapshot/apply, `POST /api/loop/configurator`). Tests: `tests/test_beacon_loop_actions.py`. |
| ARTEX Ultra parity layer | `modules/loop/runtime_risk.py`, `egress_guard.py`, `rbac.py`, `threat_intel_hub.py`, `problem_domains.py`, `safety_lab.py`, `detection_validation.py`, `security_evolution.py`, `anti_trap.py`, `output_language.py`, `modules/loop/workspace.py`, `modules/loop_audit.py`, `modules/loop/host_triage.py`, `modules/loop/detection_pack.py` | Unified tool-call risk verdict, emergency stop/session epoch, expiring exceptions, egress allowlist, RBAC/two-person approval, threat-intel hub with quarantine/approval/rollback, 9-domain coverage matrix, trace/span audit export, safety lab, detection validation, Ed25519 signed evolution releases/policy bundles, anti-trap checks, output language directive, safe workspace browser, read-only host triage and built-in defensive detection pack. Wired into worker Guard, chain steps and every auto_pwn exploit vector (`modules/chain_runner.py`, `modules/exploit_engine/execution.py`), loop enrich anti-trap (`modules/loop/engine_goals.py`), proxy egress and Flask `/loop/security`, `/loop/workspace`, `/loop/notify` consoles; `/api/loop/security/*`, `/api/loop/intel/*` (including `/builtin/import`), `/api/loop/safety-lab`, `/api/loop/validation/*`, `/api/loop/evolution/*`, `/api/loop/workspace/*`, `/api/loop/notify/*`. Tests: `tests/test_artex_ultra_features.py`, `tests/test_loop_security_wiring.py`, `tests/test_notification_hub.py`. |
| Persistent notification hub | `modules/notification_hub.py` + `modules/notify.py` | SQLite channels (`dingtalk/feishu/wecom/webhook/telegram/email/slack/discord`) with severity/keyword/task/asset/event filters, realtime or digest delivery, masked secrets with destination-change re-protection, SSRF/redirect guard, HMAC webhook signing, STARTTLS email and a redacted delivery journal. Fed by `modules/loop/stores.py` `Notifier.emit` (findings/status/tasks), `modules/deception_alerts.py`, and worker/chain/exploit risk blocks; Flask page `/loop/notify` + `/api/loop/notify/*`. Tests: `tests/test_notification_hub.py`. |
| Defensive detection assets | `modules/loop/detection_pack.py`, `detections/` (`sigma/`, `yara/`, `suricata/`, `indicators/`, `attack/`, `triage/`) | Built-in LazyOwn Sigma/YARA/Suricata/indicator pack importable via the intel hub quarantine -> approval flow (`/api/loop/intel/builtin/import`) and static defender assets including `detections/triage/lazyown_host_triage.py` + `modules/loop/host_triage.py` read-only triage API. Tests: `tests/test_notification_hub.py`. |
| Chat attachments + skill zip import | `modules/loop/chat_uploads.py`, `modules/loop/skill_upload.py` | Safe per-task/session/staging chat uploads with caps, collision-safe names and manifest helper (`POST /api/loop/chat/upload`, chat UI) and hardened skill zip import rejecting traversal/symlinks/encryption/expansion, requiring `SKILL.md` (`POST /api/loop/skills/upload`, Skills UI). Tests: `tests/test_notification_hub.py`, `tests/test_artex_remaining_parity.py`. Asset gate rules with enabled/expiry (`/api/loop/security/asset-rules`, Asset rules tab), asset DSL (`modules/loop/asset_dsl.py`), redacted log ring (`modules/loop/log_tail.py`, `/loop/logs`) and enrich asset-graph writeback also live here. |
| NoA context takeover, blackboard inheritance, task archives, MCP registry, custom tools, OpenAI Responses, evidence blobs and finding bundles | `modules/loop/noa.py`, `modules/loop/blackboard.py`, `modules/loop/task_archive_package.py`, `modules/loop/mcp_registry.py`, `modules/loop/evidence_blobs.py`, `modules/loop/report_bundles.py`, `modules/loop/deadline.py`, `modules/custom_tools.py`, `modules/openai_responses_model.py`, `lazyc2/blueprints/loop_console.py` | NoA archives raw context then model/deterministic compresses before agent turns with worker restore/compress tools and `/loop/context`; live read-only blackboard reads ancestor task facts/findings/scope via recursive `source_task_ids` and prompt injection; `.tar.zst` task packages with background archive/restore/delete jobs freeze files/traffic/evidence/LLM/NoA with SHA-256 manifests (`/loop/archives`); MCP registry validates stdio/http/sse, discovers/caches tools with TTL and exposes `mcp__server__tool` agent specs (`/loop/mcp`); custom tool CRUD/editor/test (`/loop/tools`, `/api/tools/custom`); `openai-responses` provider in factory/pool; raw wire download route; content-addressed evidence blobs with checksums/ranges/links; per-finding report bundle JSON + stale-report warnings; TaskClock clamp in worker/planner/tool protocol. Tests: `tests/test_artex_full_parity.py`. |
| Runtime policy, egress enforcement + audit/evolution completion | `modules/loop/runtime_risk.py`, `modules/loop/egress_guard.py`, `modules/loop/guard.py`, `modules/loop_audit.py`, `modules/loop/threat_intel_hub.py`, `modules/loop/security_evolution.py`, `lazyc2/blueprints/loop_security.py` | DB-persisted runtime/egress policy and decisions API; guard always runs risk assessment, blocks non-proxy egress/`web_search` under enforce, emits credential-write/process-tamper/exfil-chain/secret-env/anti-trap signals, expires taint; audit verifies re-chained trim, events/health/timeline/verify endpoints; intel state machine, feed toggle, quarantine promote/reject, size caps; evolution findings-from-validation, policy snapshot, release package/verify/diff/rollback, key status/rotate. `/loop` GUI: Notify + Approvals nav, runtime/egress controls, audit queries, intel quarantine, evolution findings/releases, raw LLM records, chat mentions/conversations, notify edit/retry. Tests: `tests/test_artex_remaining_parity.py`, `tests/test_artex_ultra_features.py`, `tests/test_notification_hub.py`. |
| Operator task admin + findings workflow | `modules/loop/task_admin.py`, `modules/loop/finding_workflow.py`, `lazyc2/blueprints/loop_admin.py` | Task metadata (`name`/`pinned`), delete, batch control, scope/goals/constraints CRUD, attached assets/asset-refs/intent-assets/coverage-graph, intent pause/resume/cancel/message/rerun, task LLM resolution; cross-task finding catalogue/groups/stats/asset-tree/export (md/json/md-zip), lineage, deepen follow-up intents, persisted retest records, patch/delete. Both `/api/loop/...` and upstream `/api/tasks/...`, `/api/exploration/findings/...` aliases. Tests: `tests/test_artex_missing_parity.py`. |
| Intercept/asset-gate admin | `modules/loop/intercept_admin.py`, `modules/loop/guard.py`, `modules/loop/state.py` | Rich intercept rule CRUD (id/name/match_target/match_type/enabled/expiry/timeout), tool-name matching, tool-config allowlist, judge config (allow/ask/deny + timeout) and judge-lane usage, approval history/detail/execution, global/task asset block-allow rules with expiry/toggle. Tests: `tests/test_artex_missing_parity.py`, `tests/test_loop_intercept_rules.py`. |
| Conversations + side questions + observability | `modules/loop/conversation_admin.py`, `modules/loop/observability.py` | Conversation CRUD/messages/stop/batch delete over TaskChat sessions, persisted side-question request lifecycle (ask/events/cancel/idempotent request_id), token usage/daily/conversation stats, command/tool stats, built-in/custom tool catalogue + overrides/reset, skill inventory/missing/usage, LLM models/test/pool/reset/retry-policy/profiles/records aliases. Tests: `tests/test_artex_missing_parity.py`. |
| Agent editor + assets/companies + ScopeSentry | `modules/loop/agent_admin.py`, `modules/loop/asset_admin.py`, `lazyc2/blueprints/loop_agents.py`, `lazyc2/blueprints/loop_admin.py` | Built-in/custom agent CRUD/config, prompt overrides/versions/variables/preview, per-run and task-timeout wrap-ups, agent→MCP/skill visibility, triggers; global asset CRUD/counts/DSL, company CRUD/scopes/asset counts/reattribution; ScopeSentry status/datasource/projects/tasks with masked key and payload overlay; `/api/workspace/*` upstream aliases. Tests: `tests/test_artex_missing_parity.py`. |
| Legacy APIs + v1 security parity | `modules/loop/settings.py`, `modules/loop/skills_admin.py`, `modules/loop/safety_lab.py`, `modules/loop/detection_validation.py`, `modules/loop/security_evolution.py`, `modules/loop/threat_intel_hub.py`, `modules/loop/rbac.py`, `lazyc2/blueprints/loop_compat.py`, `lazyc2/blueprints/loop_security_v1.py`, `templates/loop_settings.html` | `/api/settings`, `/api/update/*` (git self-update), `/api/logs*`, `/api/traffic*`, `/api/exploration/*`, `/api/chat*`, `/api/mcp*`, `/api/notify*`, `/api/skills*` filesystem manager, finding-traffic binding routes and `/loop/settings`; complete `/api/v1/security/*` for intel sources/imports/rules/indicators/STIX, RBAC users/passwords, runtime policy/emergency/decisions, audit events/export/health/timeline, versioned safety-lab scenarios/runs, validation cases/runs/import/cancel/report, evolution findings/proposals/gate/releases by id/version with package/verify/diff/rollback. Tests: `tests/test_artex_legacy_parity.py`. |

<!-- readmenator-agent-kb-link -->
## Project Knowledge Base (MUST read before coding)

Generated offline by [ReadMenator](https://github.com/grisuno/ReadMenator) (zero-token static analysis). Humans: `KNOWLEDGE_BASE.md`.

0. Memory: `cat readmenator-agent/MEMORY.md` (business rules, workflow, constraints, style, done criteria, session log). Record new decisions with `readmenator . remember "<note>" --kind decision`.
1. Freshness: `readmenator . fresh` (exit 1 means stale: run `readmenator . --rebuild`). Without the CLI, compare `git_commit` in `readmenator-agent/MANIFEST.json` with `git log -1`.
2. Orient: `ls *.md readmenator-agent/ readmenator-wiki/`, then read `readmenator-wiki/index.md` (big picture, communities, god nodes).
3. Locate: `grep -n '<keyword>' readmenator-agent/INDEX*.md readmenator-agent/SYMBOLS*.md` before any `glob` over sources; for questions use `readmenator . ask "<question>"` (GraphRAG, `--global` for overviews).
4. Context: `cat readmenator-agent/KB_<subsystem>.md` for the subsystem you touch.
5. Before editing: `grep -n '<file>' readmenator-agent/GOTCHAS.md readmenator-agent/SECURITY.md` (blast radius, cycles, findings).

Also: `API*.md` (public functions, one line each), `ARCHITECTURE*.md` (dependency pairs), `recipes/*.md` (grounded task steps). Large docs are paged as `NAME_p2.md`, so always grep with `NAME*.md`.

    pip install readmenator && readmenator . --rebuild
<!-- /readmenator-agent-kb-link -->
