# Loop Console

The Loop Console is the C2 operator surface for the autonomous loop. It is a
Flask/Jinja + vis-network console mounted by
`lazyc2/blueprints/loop_console.py`; it adds no loop logic and delegates to the
existing engine and stores.

## Pages

| Page | Route | Purpose |
|------|-------|---------|
| Board | `/loop` | Task fleet counters, engine mode, start form, process list |
| Task detail | `/loop/task/<task_id>` | Tabs: Overview, Graph, Coverage, Findings, Intercept, Sessions, Report |
| Findings | `/loop/findings` | Findings table, evidence viewer, one-click retest |
| Traffic | `/loop/traffic` | Captured traffic search and record detail |
| Assets | `/loop/assets` | Asset graph search by kind/value |
| Agents | `/loop/agents` | Prompt/wrap-up editor and trigger management |
| LLM | `/loop/llm` | Pool members, breaker state, per-member reset |
| Intercept | `/loop/intercept` | Guard rules, judge config, pending asks and chain approvals |
| Chat | `/loop/chat` | Operator chat, hints/intents/goals steering, side questions |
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
- `GET|POST /api/loop/{templates,categories,companies,catalog}`
- `GET|POST /api/loop/archives`, `POST /api/loop/archives/restore`
- `GET|POST /api/loop/triggers`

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
