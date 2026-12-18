# Upstream ideas review

What we read in each cloned upstream, what was adopted, and what was
deliberately not. Clones live under `external/.exploit/` (gitignored) and
are review material only.

## Caldera (Apache-2.0)

Reviewed: `app/planners/`, `app/objects/c_ability.py`,
`app/utility/base_world.py` (requirement checking), operation state model.

**Adopted (reimplemented LazyOwn-native):** declarative ability
requirements as fact predicates (`all`/`any`/`none`) instead of a
hardcoded technique table. Implemented in `modules/emulation/predicates.py`
and merged into the planner scoring; configured from
`orchestrator.emulation.technique_requirements`.

**Evaluated, not adopted:** the bucket planner state machine (our engine
already has a stage scheduler plus the `Frontier` intent queue) and the
agent/link model (we have the C2 beacon and worker board). Our existing
`op_*`/`ttp_*`/`plan_*` commands already cover operation lifecycle.

**Registration:** `lazyaddons/caldera_api.yaml` (query a running server
API; clone stays at `external/.exploit/caldera`, same path the legacy
`caldera` shell command uses).

## ZERO-X prompt injector (no license — all rights reserved)

Reviewed: `install-*.ps1`, `src/lib/hs.ts`, `src/data/targets.ts`,
`scripts/scan-secrets.mjs`.

**Adopted (patterns only, no code copied):** marker-delimited injection
blocks with idempotent re-apply, one-time exact-byte backup, read-back
verification, a state manifest, and legacy-signature detection for blocks
written without markers. Reimplemented in `modules/lazy_promptpacks.py`
(`lazypack` CLI, `/api/promptpacks/*` C2 routes).

**Not adopted:** the jailbreak prompt content and the client-patching
logic; those stay upstream and outside LazyOwn.

**Registration:** `lazyaddons/prompt_injector.yaml` (runs the upstream
headless secret scanner against a build directory).

## ArtexPot (PolyForm Noncommercial 1.0.0)

Reviewed: `honeypots/*` designs, `common/`, `c2/` session protocol.

**Adopted (idea only, no code copied):** honeypot artefacts that catch an
intruder in the normal handling of a file, reduced to detection-only
canaries: new honeytoken kinds `pickle_backup`, `git_config` and
`advisory_poc` in `modules/honeytokens.py`. The pickle performs exactly
one HTTP GET to the canary URL on load (no shell, no persistence, no
exfiltration) and `canary_url` defaults to the running lazy OOB canary
(`lazyoob`). Alerts flow through the existing deception alert backbone.

**Not adopted:** in-memory implants and the code-execution payload chain
(licence forbids reuse, and LazyOwn's deception stack is canary-based by
design). Their DH session handshake was compared against the beacon
protocol; ours already has HMAC-signed messages plus C2 certificate
pinning.

**Registration:** `lazyaddons/agent_honeypot.yaml` (runs the demo lab).

## Naming

No upstream brand survives in LazyOwn code: ported concepts use
LazyOwn-native names (`predicates`, `prompt packs`, canary honeytokens).
Upstream names appear only in this document, the addon YAML `author`/
`tool.name` metadata pointing at the upstream project, and file paths.

## ARTEX (AGPL-3.0)

Reviewed: `agent/`, `server/`, `traffic/`, `knowledge/`, `sidequestion/`, `llmpolicy/`, `llmrec/`, `llmpool/`, `docs/`, `RSI.md` and `README.md`.

**Adopted (ideas reimplemented LazyOwn-native, no Go code ported):** the loop harness split into single-contract modules (task brief, hypothesis ledger, capability ledger, duplicate-intent filter, planning continuations, execution guards, tool RAG, context telemetry, prompt-prefix ordering, coverage frontier, dreamer, triage model, noise governor, token estimates, side questions, cold compaction, planner bridge, terminal reasons, wrap-up settlement, task FSM, claim leases, event store, untrusted-data boundary and citation evidence); the worker intent-scoped view; per-task lesson extraction with `off`/`shadow`/`inject` modes; the discovery-coverage gate before route-exhaustion claims; identity diff for authorization-test traffic; the offline ATT&CK/CWE/WSTG knowledge pack; the value-sweep loop detector; the skill usage/miss ledger with its gap backlog; the per-task outcome baseline; planner wait validation; noise-profile scanner guidance, the resumable ask_operator hand-off (browser takeover reuses the existing cookie sync), HAR traffic export with credential-header redaction, and provider-refusal failover; plus the planner/worker tool surfaces for all of them in the CLI and the Flask loop console.

**Evaluated, not adopted:** the provider cache-affinity HTTP transport and session-recovery ladder (provider-specific; LazyOwn keeps its own LLM pool/health), S3-backed task archives (local task archives already exist), the shared-browser live view and take-over flow (LazyOwn has its own browser handling), the sandbox/landlock/egress-guard stack (LazyOwn enforces scope through its own guard and runner), PostgreSQL-specific storage, and RSI loop C (harness self-editing). Loop C is documented upstream as not built; LazyOwn adopts only loop B (lessons) and leaves prompt/harness edits to an operator-gated benchmark process.

**Data licenses:** `modules/data/knowledge/` carries ATT&CK, CWE and WSTG data generated from their official sources. They keep their own terms (MITRE ATT&CK/CWE terms, OWASP CC-BY-SA-4.0), are not covered by AGPL-3.0, and ship with `NOTICE` plus the license texts.

**Second review (BaaRai/ARTEX current HEAD):** reimplemented the deterministic
zero-LLM passive traffic-signal idea as `modules/loop/passive_signals.py`
(CORS reflection, secret patterns, source-map/error disclosure, reflected
parameters, exposed source/config paths and open redirects; redaction,
high/medium planner delta memory, worker `traffic_signals` tool, Flask
`/api/loop/task/<task_id>/signals`, CLI `lazy_task signals`, Research page and
TUI row). Also adopted the small-local-model proof discipline from
`docs/local-models.md`: finding report tools auto-bind matching captured
traffic as proof and fact recording marks captured-output facts `observed`
when the model omits confidence. Reimplemented the deterministic chain
perceptor idea as `modules/loop/chain_perceptor.py` (capability bridge, LFI/
SSRF/SQLi/XSS/upload follow-ups, multi-account BOLA/IDOR, AI/RAG/MCP surface
chain; open-intent and inferred-fact suppression; planner candidate provider
plus Flask/CLI/TUI views). Ported per-intent task-chain rotation (#85) as the
opt-in `rotate` flag + `exhausted` member ledger in `TaskStore`, `LlmPool`
pin-first dispatch and `lazy_llm bind --rotate` / `lazy_llm rotate`. Ported
the bounded response-header and stream-idle timeout idea as
`modules/llm_timeouts.py` applied to HTTP LLM calls/streams (`lazy_llm
timeouts`, `/api/loop/llm/profile`). New unique addon `lazyaddons/artex_core.yaml`
(ARTEX upstream identity and author preserved; no name overlap with `lazyartex`/`lazyartex_mcp`/`artex*`).

**Registration:** `lazyaddons/lazyartex.yaml` (run the ARTEX server) and `lazyaddons/lazyartex_mcp.yaml` (MCP stdio bridge), plus `lazyaddons/artex_core.yaml` (upstream name/author, unique addon id). The upstream clone stays under `/tmp/opencode/ARTEX` as review material only.
