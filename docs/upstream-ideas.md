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
