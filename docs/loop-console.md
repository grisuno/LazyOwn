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
| LLM | `/loop/llm` | Pool members, breaker state, per-member reset |
| Intercept | `/loop/intercept` | Guard rules, judge config, pending asks, chain approvals and worker operator questions |
| Chat | `/loop/chat` | Operator chat, hints/intents/goals steering, side questions, live task stream |
| Catalog | `/loop/catalog` | Per-agent tool bindings and command catalogue size |

## JSON surface

All routes require an operator session; mutations enforce the shared CSRF
policy. The JSON routes reuse the loop engine and stores:

- `GET /api/loop/console/overview`, `GET|POST /api/loop/config`
- `GET /api/loop/task/<task_id>/{overview,graph,traces,coverage}`
- `GET /api/loop/task/<task_id>/traffic[/<digest>]`
- `GET /api/loop/task/<task_id>/findings/<fid>` + `POST .../retest`
- `GET|POST /api/loop/side`, `GET|POST /api/loop/chat`
- `GET|POST /api/loop/prompts` (`modules.loop.prompt_store`)
- `GET /api/loop/intercept`, `POST /api/loop/intercept/rules`,
  `POST /api/loop/intercept/decide`
- `GET /api/loop/llm/health`, `POST /api/loop/llm/retry`
- `GET /api/llm/context/summary`
- `GET /api/tasks/<task_id>/{brief,hypotheses,capabilities,frontier,dreamer,turbo}`
- `POST /api/tasks/<task_id>/{turbo,dreamer/run,dreamer/approve,dreamer/reject}`
- `GET|POST /api/loop/{templates,categories,companies,catalog}`
- `GET|POST /api/loop/archives`, `POST /api/loop/archives/restore`
- `GET|POST /api/loop/triggers`

## Launching a loop from the web

`/loop` (and the C2 dashboard auto-loops section) exposes every `auto_loop`
flag of `parse_loop_line`: target, prompt/goal, rounds, workers, timeout,
mode, profile, resume task, targets file, sandbox, step delay, max
concurrency, the four budget knobs and the budget-confirm, no-bootstrap,
no-preflight, phishing-fallback, turbo, coverage and progress toggles. The Flask route
`POST /api/loops` forwards them through `LoopSpec.options`;
`modules.loop_manager.validate_loop_options` validates each value (allowlists
for mode/profile/sandbox/task ids, numeric clamps, containment of the
targets file inside the repository) before `_loop_command` renders the argv
with `shlex.quote`.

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

## Tests

`tests/test_c2_loop_console.py` covers route mounting, archive path containment,
prompt/wrap-up override round-trips and the engine-mode resolver.
