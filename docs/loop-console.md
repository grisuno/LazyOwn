# Loop Console

The Loop Console is the C2 operator surface for the autonomous loop. It is a
Flask/Jinja + vis-network console mounted by
`lazyc2/blueprints/loop_console.py`; it adds no loop logic and delegates to the
existing engine and stores.

## Pages

| Page | Route | Purpose |
|------|-------|---------|
| Board | `/loop` | Task fleet counters, engine mode, full-flag launch form, live run console, process list |
| Task detail | `/loop/task/<task_id>` | Tabs: Overview, Live, Graph, Coverage, Coordination, Context, Lessons, Dreamer, Findings, Intercept, Sessions, Report |
| Findings | `/loop/findings` | Findings table, evidence viewer, one-click retest |
| Traffic | `/loop/traffic` | Captured traffic search, record detail, identity diff between two digests and HAR download |
| Assets | `/loop/assets` | Asset graph search by kind/value |
| Agents | `/loop/agents` | Prompt/wrap-up editor, trigger management and the skill-gap backlog |
| LLM | `/loop/llm` | Pool members, breaker state, per-member reset, local Qwen runtime profile and per-member latency/token metrics |
| Intercept | `/loop/intercept` | Guard rules, judge config, pending asks, chain approvals and worker operator questions |
| Chat | `/loop/chat` | Operator chat, hints/intents/goals steering, side questions, live task stream |
| Catalog | `/loop/catalog` | Per-agent tool bindings and command catalogue size |
| Events | `/loop/events` | Campaign event catalog (SQLite), recent engine events and event triggers; toggle catalog rows or re-seed from YAML |
| Cron | `/loop/cron` | Persistent campaign cron jobs, scheduler status, recent runs and add/run-now/toggle/remove controls |
| World | `/loop/world` | Deterministic compact full world-model projection plus read-only campaign query |
| Configurator | `/loop/configurator` | Launch schema, skill packs, destructive gate, profiles, pacing, selectors, beacon loop action ladder (`config/beacon_loop.yaml`) and resolved config |
| Skills | `/loop/skills` | Skill-pack catalogue with persistent enable/disable toggles |
| Labs | `/loop/labs` | LazyBox lab scenarios and gym families with readiness state |
| Research | `/loop/research` | Per-task objectives, web surface, experiments, captured flags, pivots and live engine events |

## JSON surface

All routes require an operator session; mutations enforce the shared CSRF
policy. The JSON routes reuse the loop engine and stores:

- `GET /api/loop/console/overview`, `GET|POST /api/loop/config`
- `GET /api/loop/configurator` + `POST /api/loop/configurator`, `GET /api/loop/options`, `GET|POST /api/loop/skills`
- `GET /api/loop/task/<task_id>/{plan,capabilities,web,identity,objectives,signals,chains}`
- `GET /api/loop/{pivots,labs,experiments,flags}`
- `GET /api/loop/stream` (SSE; `after`/`after_id`, `task`, `kind`, `follow=1`, `once=1`, `poll`, `max_sec`; defaults to one replay batch, EventSource uses `follow=1`)
- `GET /api/loop/task/<task_id>/{overview,graph,traces,coverage}`
- `GET /api/loop/task/<task_id>/traffic[/<digest>]`
- `GET /api/loop/task/<task_id>/findings/<fid>` + `POST .../retest`
- `GET|POST /api/loop/side`, `GET|POST /api/loop/chat`
- `GET|POST /api/loop/prompts` (`modules.loop.prompt_store`)
- `GET /api/loop/intercept`, `POST /api/loop/intercept/rules`,
  `POST /api/loop/intercept/decide`
- `GET /api/loop/llm/health`, `POST /api/loop/llm/retry`
- `GET|POST /api/loop/llm/profile` — resolved local Qwen/llama.cpp profile,
  scheduler counters and runtime metrics; POST accepts editable profile keys
  validated by `modules.local_llm_profile`
- `GET /api/llm/context/summary`
- `GET /api/tasks/<task_id>/{brief,hypotheses,capabilities,frontier,dreamer,turbo}`
- `POST /api/tasks/<task_id>/{turbo,dreamer/run,dreamer/approve,dreamer/reject}`
- `GET|POST /api/loop/{templates,categories,companies,catalog}`
- `GET|POST /api/loop/archives`, `POST /api/loop/archives/restore`
- `GET|POST /api/loop/triggers`
- `GET /api/loop/events`, `POST /api/loop/events/{seed,toggle}` — event catalog, recent engine events and event triggers
- `GET /api/loop/cron`, `POST /api/loop/cron/{add,toggle,remove,run,scheduler}` — persistent campaign cron
- `GET /api/loop/world`, `GET /api/loop/world/query` — compact full world model and read-only query

## Launching a loop from the web

`/loop` (and the C2 dashboard auto-loops section) exposes every `auto_loop`
flag of `parse_loop_line`: target, prompt/goal, rounds, workers, timeout,
mode, profile, resume task, targets file, sandbox, step delay, max
concurrency, the four budget knobs and the budget-confirm, no-bootstrap,
no-preflight, phishing-fallback, turbo, coverage, progress, `--skills`,
`--lab`/`--gym`, `--dry-run`, `--experiment` and
`--confirm-destructive`/`--no-confirm-destructive` toggles. The Flask route
`POST /api/loops` forwards them through `LoopSpec.options`;
`modules.loop_manager.validate_loop_options` validates each value (allowlists
for mode/profile/sandbox/task ids, numeric clamps, containment of the
targets file inside the repository) before `_loop_command` renders the argv
with `shlex.quote`.

## Skills, labs, action tools and destructive gate

Skill packs are declared once in `modules/loop/skills.py` and ordered web →
credentials → pivot → postexp → AD → beacon → labs → research. The
`--skills` launch option selects a subset; toggles persist through the
Configurator, Skills page, CLI (`lazy_skill`) and TUI. `--lab`/`--gym`
record the active lab context used by `skill_plan` proposals and
`--dry-run` prints the resolved plan without executing.

Worker action tools (`modules/loop/action_tools.py`) extend the agent
beyond shell commands: `skill_plan`, `experiment_record`, `capture_flag`,
`install_tool`, `pivot_open`/`pivot_close`/`pivot_status`,
`beacon_deploy`, `beacon_status` and `beacon_task`. They never bypass the
worker pipeline: remote commands and beacon deployment still pass scope,
deny, sudo and guard preflight; `install_tool` only runs allowlisted
recipes; pivot helpers only record state. `beacon_deploy` wraps
`lazy_handoff.maybe_beacon_handoff` and uses the `orchestrator.handoff`
configuration (`enabled`, `on_live_beacon: new_id|reuse|skip`, `rounds`).
The default `new_id` starts a fresh beacon handoff with a new client id
when a beacon on the host is already live; an in-flight beacon loop is
never duplicated. `loop_beacon_handoff` remains the legacy enabled flag.

Destructive commands that reach the `confirm` stage (`ask` or opsec
confirm) can be auto-approved when `orchestrator.confirm_destructive` is
false (payload → profile → default true; per-task launch context wins).
Deny verdicts are never bypassed. The Flask Configurator, CLI and TUI
expose the toggle; `--confirm-destructive`/`--no-confirm-destructive`
override it per run.

The Research page consumes `GET /api/loop/stream?task=<id>&follow=1` with
EventSource for live engine events (cursor via `after`/`Last-Event-ID`,
automatic reconnect; plain non-follow requests return one replay batch).

## Local Qwen runtime profile

`modules/local_llm_profile.py` resolves one validated profile for the local
llama.cpp server (`model`, `host`, `slots`, `context_tokens`, `prompt_tokens`,
`response_tokens`, `reserve_tokens`, `temperature`, `top_p`, `seed`,
`enable_thinking`, `kv_cache_type`, `flash_attention`, batching and thread
settings, `queue_timeout_sec`, `metrics_enabled`, `local_only`). Precedence is
module defaults < YAML profile `local_llm` < payload
`orchestrator.local_llm` < `LLAMACPP_*` launcher environment overrides.
`scripts/lazy_llamacpp_serve.sh` consumes `server_flags()` so server flags and
client budgets cannot drift.

The Loop Console `/loop/llm` page shows the profile and runtime metrics;
`/api/loop/configurator` includes a `local_llm` section and accepts an
allowlisted `local_llm` patch. The CLI exposes `lazy_llm profile` and
`lazy_llm metrics`; the Textual dashboard Config tab and POC sidebar show the
resolved profile; `lazygui` receives it through `loop_config_changed` and
renders the local model summary in the Loops panel.

`modules/loop/llm_scheduler.py` orders in-process local slot requests by
priority (`operator`, `planner`, `worker`, `retest`, `reporter`,
`background`) and `modules/loop/llm_metrics.py` stores duration/token/attempt
counters in the shared loop SQLite database. `modules/loop/prompt_builder.py`
packs stable-first, priority-ordered prompt blocks under the profile token
budget and records omitted block names.

Per-task LLM chains support opt-in per-intent rotation: `lazy_llm bind
<member...> --rotate --task T` (or `lazy_llm rotate on|off --task T`) spreads
worker intents round-robin across ready members while keeping the chain as the
failover tail. A member that answers with explicit quota exhaustion is recorded
in the task chain's `exhausted` list and omitted from later rotations until the
chain is rebound; `lazy_llm chain --task T` shows the active head, rotation
state and exhausted members.

HTTP providers use bounded timeouts from `modules/llm_timeouts.py`:
`LAZYOWN_LLM_CONNECT_TIMEOUT` (default 10s),
`LAZYOWN_LLM_RESPONSE_HEADER_TIMEOUT` (default 300s) and
`LAZYOWN_LLM_STREAM_IDLE_TIMEOUT` (default 180s, reset per read chunk). Values
accept plain seconds or `ms`/`s`/`m`/`h`, are clamped to 24h and fall back on
invalid input. `lazy_llm timeouts` and the `timeouts` key of
`GET /api/loop/llm/profile` expose the resolved budgets; the `/loop/llm` page
renders them alongside the profile.

## Passive traffic signals

`modules/loop/passive_signals.py` extracts deterministic zero-LLM leads from
recorded HTTP exchanges (CORS reflection with credentials, secret-shaped
tokens, source maps, stack-trace/error disclosure, reflected query parameters,
directory listings, exposed `.git`/`.env` files and open redirects). Raw
secret values are redacted before any prompt or API response. The planner gets
only new or severity-escalated high/medium leads per round and remembers what
it showed; `traffic_signals` exposes the list to the worker, CLI
(`lazy_task signals --task T`), the Flask Research page and the TUI Research
tab. The Flask route is `GET /api/loop/task/<task_id>/signals`.

Worker-free report paths enforce evidence even when a small local model skips
prompt rules: `report_finding` auto-binds the matching recorded exchange as
the finding proof, and `record_fact` labels a fact `observed` when its text is
present in captured tool output.

## Unlocked chains

`modules/loop/chain_perceptor.py` evaluates fixed precondition -> next-hop
rules over observed facts, declared findings and the capability ledger
(capability bridge, LFI -> secrets/RCE, SSRF -> internal pivot, SQLi -> auth or
exec, multi-account BOLA/IDOR, XSS -> privileged action, upload -> exec/stored
XSS, AI/RAG/MCP surface -> prompt injection/OOB). It reads credential metadata
(domain and usernames only, never passwords), suppresses already-open chains
and inferred/target-response facts, and emits intents through the `chains`
candidate provider plus a bounded planner prompt block. Operator views:
`GET /api/loop/task/<task_id>/chains`, Research page panel, `lazy_task chains`,
and TUI Research rows.

## Coordination, context, lessons and dreamer

The task detail page adds four operator tabs backed by read-only JSON routes:

- **Coordination** joins the task brief (active goals, in-flight intents and
  lease holders, latest facts/findings), the hypothesis ledger and the
  exploitation capability ledger. A closed hypothesis is never re-tested by a
  variant intent unless the planner supplies fresh evidence and a reopen reason.
- **Context** renders size-only LLM context telemetry from
  `modules.loop.context_telemetry`: system static/dynamic bytes, tool schema
  bytes, message-role bytes, tool-result bytes, token usage and the cache-read
  ratio. No prompt or tool content is stored.
- **Lessons** lists evidence-gated lessons distilled from this task's traffic
  (`/api/loop/task/<id>/lessons`). The mode is `off`, `shadow` (store only) or
  `inject` (also feed the fenced reference-lessons prompt block); a lesson is a
  local prior, never ground truth.
- **Dreamer** lists consolidation candidate batches. A pass is opt-in and
  tool-free; approving a batch writes ordinary graph nodes marked
  `origin: dreamer`, `confidence: inferred` and `verification: unverified`.

The Intercept tab lists pending `ask_operator` questions: a plain answer or a browser hand-off (the operator completes the page in their synced browser, then the C2 reuses those cookies through `browser_sync`).

The Overview tab also shows the task outcome baseline (estimated tokens and skill misses) from `/api/loop/task/<id>/outcome`.

The header `turbo` switch sets the per-task approval mode. Turbo only accepts
pending intercepts, records the decision in activity, and never overrides a
deny rule. The Coverage tab and `/api/tasks/<id>/frontier` expose the ranked
coverage frontier in coverage mode.

## Live console

`static/js/loop_console/live.js` is the shared operator feed:

- `attachLoopLog(loop_id)` tails the loop subprocess stdout through
  `GET /api/loops/<loop_id>/log`, so the full cmd2 output stays visible.
- `attachActivity(task)` tails the task activity SSE endpoint
  `GET /api/loop_broadcast/stream`, so planner/worker records arrive with
  their cursor and reconnect without gaps.
- Model text streams as a typing bubble: `modules/loop/model_stream.py`
  batches the LLM `on_delta` fragments into real `stream` activity records
  (instead of a character counter), and `LlmPool.complete` writes a final
  `model` record when the backend did not stream.
- Commands, tool output, findings, plan decisions and engine status render
  as distinct entry types with category filters, text search, follow mode and
  a new-output jump button.

The same feed is mounted on the task detail Live tab, the board live run
drawer, the chat page and the C2 dashboard model stream panel.

## Engine mode

`payload.json` -> `loop_engine` selects the planner path:

- `harness` (default): the agentic planner is the sole intent generator and
  workers own tool choice.
- `classic`: disables the agentic planner so the deterministic and LLM-candidate
  paths drive intents (legacy behaviour).

Set it from the Board page, the orchestrator TUI (`Loop engine` field) or
`assign loop_engine classic`.

## Prompt overrides

The Agents page edits the editable prompt bodies and wrap-up prompts for every
lane (`goals`, `planner`, `worker`, `mainagent`, `reporter`, `retester`). Only
the body is stored (`sessions/lazy/prompt_overrides.json`); the code-owned
artifact tail, disabled tools and turn budget still come from the harness, so
an override can never silence a guardrail. `harness_prompts.effective` and
`effective_wrapup` read the override at render time.

## Campaign events, persistent cron and compact world model

- **Events**: `modules/campaign_events.py` materializes `config/campaign_events.yaml`
  into the SQLite `campaign_events` catalog (runtime truth) and matches recent
  `engine_events` rows by watermark with digest-window dedupe. `ChainRunner`
  publishes `chain_finished`/`chain_failed` with failed steps, failure classes,
  fallback status and gym/scenario context; the `event` trigger kind dispatches
  bounded `triggered_agent` specialists (including the `mutator` when a chain
  and its fallback both fail) with the event evidence. Legacy `event_config.json`
  C2 surfaces stay unchanged. CLI: `lazy_cron`/event console APIs.
- **Cron**: `modules/campaign_cron.py` stores jobs and run history in
  `loop_state.db` (`campaign_cron`, `campaign_cron_runs`) with `HH:MM`,
  `every:<seconds>` and 5-field crontab schedules, atomic `next_run` claims,
  misfire `skip`/`run_once`, and `command`/`chain`/`task` job kinds. Due jobs
  fire from the engine round `cron` stage and the daemon `campaign_cron_loop`
  role; apscheduler is used when installed with a stdlib thread fallback. The
  CLI `cron` (legacy syntax) / `lazy_cron`, MCP `lazyown_cron_schedule` and the
  lazy_orchestrator Cron tab all delegate to the same store.
- **World**: `modules/world_model_compact.py` renders deterministic TSV/text
  sections (`hosts`, `services`, `vulns`, `creds`, `notes`, `emails`, `domains`,
  `pivots`, `graph`, `sections`, `artifacts`) with priority budgeting and
  redacted credential availability. `render_full_block` is injected, fenced,
  into planner/worker/triggered prompts and worker code-mode prompts; the
  target-only `campaign_state` lines delegate to its `host_lines`. The
  `world_model_query` tool (`modules/loop/campaign_query.py`) gives agents
  read-only navigation over the world model, events, campaign timeline, cron,
  triggers and session artefacts.

## Tests

`tests/test_c2_loop_console.py` covers route mounting, archive path containment,
prompt/wrap-up override round-trips and the engine-mode resolver.
`tests/test_loop_console_loop_surfaces.py` covers the Events/Cron/World pages and
their CSRF-guarded APIs; `tests/test_world_model_compact.py` covers the compact
serializer, prompt wiring and query tool.
`tests/test_loop_service.py` covers the service projections, SSE route and
new pages; `tests/test_loop_action_tools.py`, `tests/test_loop_skill_registry.py`,
`tests/test_loop_destructive.py`, `tests/test_loop_configurator.py` and
`tests/test_loop_launch_schema.py` cover the action tools, skill packs,
destructive gate, configurator and launch schema.
