# Crown Jewels Improvement Plan

The four subsystems that carry the framework are the autonomous loop
(`modules/lazy_loop.py` + `modules/loop/`), the beacon loop
(`modules/beacon_loop.py`), `auto_pwn` (`modules/autonomous_exploit_engine.py`
+ `modules/exploit_engine/`) and the APT chain engine
(`modules/chain_runner.py` + `modules/chain_registry.py`). This plan keeps
their improvement aligned with the honesty/hardening doctrine in
[`capability-matrix.md`](capability-matrix.md): every capability ships with
an implementation, a regression test, a detection artefact and an authorized
use boundary. No capability is "improved" by widening a claim; it is improved
by making the claim provable.

## Where the in-progress plan stands

| Phase | State in the working tree | Evidence |
|---|---|---|
| 0 — Truth in README | done | `docs/capability-matrix.md`, `core/claims.py`, `scripts/check_claims.py`, `tests/test_capability_honesty.py`; README says "fileless is Hacktricks' category", "diskless, not invisibility" |
| 1 — C2 hardening | done (registration identity is HMAC-bound; challenge-response is native to the external implant) | socket/config auth invariants (`tests/test_capability_honesty.py`), HMAC default + auto-privesc opt-in (`docs/audit-remediation.md` P0/P1), first-checkin exactly-once and pruning (`tests/test_beacon_first_checkin.py`, `tests/test_loop_hardening_quickwins.py`) |
| 2 — Implant gap | bounded + detection | matrix labels BOF `external`, sleep obfuscation `catalogue`, SOCKS `spec`, JA3 `profile`; each has a Sigma/YARA artefact under `docs/detection/` enforced by `check_matrix_contract` |
| 3 — RunELF / diskless | done (docs + process flag + contract test) | `bofs/README.md`, `QUICKSTART.md`, `BSB_INPROCESS` flag, `tests/test_stage_inprocess.py` |
| 4 — Process | done (first pass) | `docs/remediation-matrix.md`, `docs/good-first-issues.md`, `scripts/self_red_team.sh`, `.github/workflows/self-red-team.yml` |

Shared primitives already exist and must be reused rather than duplicated:
`core.command_scope.command_scope_refusal`, `modules.lazy_loop.Guard`,
`modules.chain_runner.ChainRunner(authorize=...)`, `modules/loop/tokens.py`
(`TokenLedger`, `TerminationPolicy`), `modules/loop/evidence.py` (verbatim
citations), `modules/loop/leases.py`, `modules/loop/boundary.py`,
`modules/chain_state.py` (bounded checkpoints) and `core.atomic_store.file_lock`.

---

## 1. Autonomous loop (`modules/lazy_loop.py`, `modules/loop/`)

Already strong: leases, token ledger, evidence citation, planner bridge, task
FSM, event store, deviations, blindspot, commander, fail-closed guard and a
gated retester. The gaps are observability and fail-soft silence, not missing
features.

| # | Gap | Change | Acceptance test |
|---|---|---|---|
| L1 | `run_round` wraps most stages in `try/except: pass`, so a broken enrich/scheduler/planner looks like a quiet round | Emit one structured `stage_summary` record per round: stage, status, duration, error. Fail-soft stays, but is visible in activity + `loop_audit` | new `tests/test_loop_stage_summary.py`: a stage raising is reported `failed`, the round still completes |
| L2 | Fixed worker budget regardless of queue depth or frontier state | Adaptive `grow_to(min(worker_cap, len(pending_intents)))`, keep `TargetLimiter` max | worker count asserted against a mocked frontier |
| L3 | Planner candidates are not cost-ranked before execution | Feed `TokenLedger` per-intent estimate into `Planner.refine` ordering when budget is tight | planner test: cheapest adequate candidate first on low budget |
| L4 | Success is loose ("goals checked" ≠ proven) | Make task termination require a machine-checkable goal contract (`engine_goals`) plus evidence, mirroring chain verdicts | loop e2e: no evidence -> status not "done" |
| L5 | Reproducibility: no seed/config snapshot per run | Snapshot RNG seed, limits, enabled stages into the audit trail at `run()` start | audit record present and stable |

## 2. Beacon loop (`modules/beacon_loop.py`)

Already has: first-checkin gate, LLM-then-heuristic planning, reverse/socks
pivot with fallback and `atexit` cleanup, kill-chain advancement.

| # | Gap | Change | Acceptance test |
|---|---|---|---|
| B1 | Planned commands bypass the scope/guard gates the loop and chain enforce | Route every `plan` command through `command_scope_refusal` + `Guard` before `queue_beacon_command`; log refusals | out-of-scope candidate is never queued |
| B2 | "planner exhausted" is reported `success` with no evidence | Grade outputs (evidence / `ctf_capture`) before success; otherwise `incomplete` | no output -> verdict != success |
| B3 | `queued_all` is in-memory, so restart re-queues duplicates | Persist a plan ledger per beacon under `sessions/` with `file_lock`; dedupe on load | restart test: no duplicate queue entries |
| B4 | No opsec pacing between queued commands | Reuse the chain pacer / configurable jitter between enqueues | pacer called N-1 times for N commands |
| B5 | No parity with loop audit | Emit per-round decision records (planned, refused, queued, pivot) into `loop_audit` | audit rows exist per round |

## 3. auto_pwn (`modules/autonomous_exploit_engine.py`, `modules/exploit_engine/`)

Already has: singleton engine, circuit breaker, deadline, heartbeat, coverage
mode, CVE de-duplication, target-bound privesc/pivot (`target_io.run_on_target`).

| # | Gap | Change | Acceptance test |
|---|---|---|---|
| A1 | `shell_obtained` is an output substring match | Gate success through the shared evidence/verdict finalizer used by chains | fake target: no evidence -> not success |
| A2 | No checkpoint/resume; `_attempted_cves` is cleared per call and lost on crash | Write a bounded run checkpoint (`chain_state` pattern) after each vector; resume skips attempted CVEs | resume test: attempted CVE not retried |
| A3 | No internal scope gate; safety relies on callers/MCP | Accept `authorize` callback and refuse a target/step that fails it, like `ChainRunner` | direct call on out-of-scope target refuses |
| A4 | Singleton state shared across targets/threads | Per-target context or a lock around `_attempted_cves`/stealth | concurrent targets do not contaminate attempted set |
| A5 | No detection artefact per exploited vector | Emit Sigma/YARA reference alongside each successful vector in the summary/report | summary rows carry a detection id |
| A6 | No plan-only mode | `dry_run` flag returns the ranked plan without execution | dry run executes nothing |

## 4. APT chain engine (`modules/chain_runner.py`, `modules/chain_registry.py`)

Already strong: gates, retries, fallback depth, evidence-gated verdicts,
approval, bounded checkpoints (`_bounded_json`), replanners, deviations ledger,
per-command `authorize=` (CLI) and per-step guarding through the loop worker.

| # | Gap | Change | Acceptance test |
|---|---|---|---|
| C1 | `authorize=` is wired in the CLI; confirm every surface passes it (loop steps already guard per step, MCP path) | Single `authorize` builder reused by CLI, loop stepwise and MCP so all three share `command_scope_refusal` | three-surface test: identical refusal text |
| C2 | Only wall-clock budget; no cumulative step-abort on runaway | Track cumulative step time/tokens; abort remaining steps past a configurable cap | chain exceeding cap ends `blocked`, later steps not run |
| C3 | Resume can re-run a destructive step | Idempotency key per `(run_id, step_id)`; skip a step already `ok` on resume | resume skips completed destructive step |
| C4 | Detection content not attached to outcomes | Map step technique -> Sigma/YARA id in `StepOutcome`/report | outcome carries detection id |
| C5 | Deviations exist but are not surfaced in the run report | Include the deviations ledger summary in `render_result` | report section present |

---

## Transversal rule (Phase 2)

Every offensive capability is published with **(1)** implementation file, **(2)**
regression test, **(3)** detection content (Sigma/YARA), **(4)** authorized-use
note. Extend `docs/capability-matrix.md` to this four-column contract and let
`scripts/check_claims.py` fail when a `native` row lacks any column. This is the
piece that turns the framework into research material instead of a tool that
external auditors have to police.

## Sequencing

1. **Now (days):** L1, B1, A1, A3 — close silent failures and missing gates;
   they are small and add the most trust.
2. **Next (1–2 weeks):** L4, B2, B3, A2, C2, C3 — evidence-gated success and
   resumability across all four.
3. **Then:** B4/B5, A4/A5, C4/C5, L2/L3/L5 — parity, detection, observability.
4. **Phase 2 closures** (BOF, sleep, JA3, SOCKS) proceed technique by technique
   under the transversal rule.
5. **Phase 4:** public remediation matrix, fuzz cadence, good-first-issue batch.

## Definition of done

- No crown-jewel success is an unchecked self-report; every "done"/"success"
  binds to evidence.
- Every planned or executed command passes the same scope + guard gate no
  matter which subsystem produced it.
- Crash/restart never re-runs an attempted vector or destructive step.
- Every capability row is green or honestly labelled, with detection and an
  authorized-use note.
