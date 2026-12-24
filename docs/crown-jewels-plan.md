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

The phase 0-3 hypothesis backlog at the end of this document extends this
sequence. The gap audit below supersedes stale rows in the tables above.

## Definition of done

- No crown-jewel success is an unchecked self-report; every "done"/"success"
  binds to evidence.
- Every planned or executed command passes the same scope + guard gate no
  matter which subsystem produced it.
- Crash/restart never re-runs an attempted vector or destructive step.
- Every capability row is green or honestly labelled, with detection and an
  authorized-use note.

## Gap audit (2026-12-23)

Verified against code, tests and git history; this file was written at
`b2856f5a` and never updated after most of its rows were closed. No code was
changed for this audit.

| Row | Verified state | Evidence |
|---|---|---|
| L1 | PARTIAL, doc stale | `_run_stage` emits `stage_summary` (`modules/loop/engine_core.py:584-616`, `:999-1004`, `tests/test_loop_stage_summary.py`, `b2856f5a`); scheduler/triggers/exports still `try/except: pass` and `stage_summary` is missing from `TIMELINE_ACTIVITY_KINDS` (`modules/loop_audit.py:47-49`) |
| L2 | OPEN | `modules/loop/engine_core.py:771`, `:895-898` fixed `workers`, not frontier depth |
| L3 | OPEN | `modules/loop/planner_core.py:467-549` orders `(priority, -node_id)`; `TokenLedger` only gates, never ranks |
| L4 | PARTIAL | `modules/lazy_finalizer.py:120-174`, `modules/loop/engine_verdict.py:270-303`, `tests/test_loop_goal_proof.py`; `engine_core.py:1631`, `:1650-1656` still set `done` without a machine-checkable goal contract |
| L5 | OPEN | `modules/loop_audit.py:155-168` `run_start` snapshots no RNG seed/limits/enabled stages; `modules/loop/decision_log.py:115-134` has `config_digest` per decision only |
| B1 | CLOSED, doc stale | `modules/beacon_loop.py:1281-1315`, `:1611-1614`, `cli/commands/command_and_control.py:1900-1926`, `tests/test_beacon_loop_authorize.py`, `b2856f5a`; only scope guard, not `Guard` intercept rules |
| B2 | CLOSED, doc stale | `modules/beacon_loop.py:375-505`, `:1597-1600`, `tests/test_beacon_loop_evidence.py`, `b2856f5a`, `1cc54083`; evidence predicates, not `ctf_capture` |
| B3 | CLOSED, doc stale | `modules/beacon_loop.py:305-340`, `:508-550`, `:1448`, `:1646`, `tla/BeaconPlanLedger.tla`, `b2856f5a`, `f14ed6bc`, `f78a70f3` |
| B4 | PARTIAL | `modules/beacon_loop.py:246`, `:260`, `:1647-1648` fixed `command_pause_s` default 0.0; no pacer/jitter reuse or test |
| B5 | PARTIAL | `modules/beacon_loop.py:553-563`, `:1652-1664` per-round `sessions/beacon_loop_audit_<client>.jsonl`, not wired to `modules/loop_audit.py` |
| A1 | PARTIAL, doc stale | `modules/exploit_engine/execution.py:66-70`, `modules/exploit_engine/outcomes.py:153-173`, `:332-357`, `tests/test_exploit_outcomes.py`, `7e8c3744`, `b2856f5a`; `lazy_finalizer.decide` not called by `auto_pwn` |
| A2-A6 | CLOSED, doc stale | checkpoint/resume `:262-301`, `:479`, `:761-794`; `authorize` `:544-551`; per-target lock `:152-153`, `:240-255`; `detection` `:744`; `dry_run` `:478`, `:638-652`; tests `tests/test_auto_pwn_resume.py`, `tests/test_auto_pwn_authorize.py`, `tests/test_auto_pwn_multi_target.py`, `tests/test_detection_map.py`; `b2856f5a`, `f3c1e0f5` |
| C1 | PARTIAL | CLI/MCP/loop stepwise wired (`cli/commands/command_and_control.py:2528`, `skills/mcp_tools/apt_chain.py:115-142`, `modules/chain_loop.py:274-283`, `b2856f5a`, `f3c1e0f5`); missing in fallback sub-runners `modules/chain_runner.py:794-813`, `cli/retry_support.py:244-254`, `modules/loop/beacon_pivot.py:238-244`, `modules/apt_distil/epochs.py:658-667`, `modules/gym_matrix_runner.py:169-177` |
| C2 | OPEN | `modules/chain_runner.py:425-430`, `:1193-1204` wall-clock and per-step attempts only; no cumulative step-time/token cap |
| C3 | PARTIAL | `modules/chain_runner.py:398-402`, `:446-457` skips `ok` steps from checkpoint; no `(run_id, step_id)` idempotency key, `modules/chain_state.py:90`, `:121` can trim `steps` |
| C4-C5 | CLOSED, doc stale | `modules/chain_runner.py:109`, `:1154` `StepOutcome.detection`; `cli/apt_chain_support.py:500`, `:538-548` deviations section in `render_result`; `tests/test_detection_map.py`, `b2856f5a` |

Companion docs also drift: `docs/security-posture.md` is still labelled v0.5.4
while tag `0.5.5` points at `4b9838e4` (128 commits later) and
`CHANGELOG.md` has no 0.5.5 entry. `docs/capability-matrix.md:21-23` remains
accurate for sleep obfuscation (`catalogue`), SOCKS5 Python adapter (`spec`)
and JA3 C2 profile (`profile only`), with two nuances: the Go implant emits a
real uTLS JA3 (`sessions/implant/implant_crypt.go:1907-1915`), which does not
match the configured profile hash, and `external/.exploit/beacon/beacon.c:2843-3106`
already ships a real C SOCKS5 CONNECT relay without a Python spec-to-relay
adapter.

## Hypothesis backlog (not shipped)

Prioritized hypotheses built on the audit above. Every item is a proposal, not
a shipped capability; promotion follows the transversal rule and the capability
claim lint (`scripts/check_claims.py`).

### Phase 0 — cheap, prevents regressions on the fastest-growing surface

| # | Hypothesis | Binding / done criterion |
|---|---|---|
| H1 | `tla/PolicyResolution.tla`: the permission algebra as a spec. `ask`/`deny`/`shadow`/`turbo` (`e00642f`), argv allow refusal for code-running programs (`f4ad144`), and lane-catalogue overrides (`c378042`) are semantics that grow commit by commit. Reuse the `check.sh` holding + deliberate-violation-witness pattern. Minimum invariants: no fast-path grants what deny forbids (`turbo` subset of full resolution); monotonicity (adding a deny never widens permissions); an argv allow rule over a code-running interpreter is rejected at construction, not evaluation. | Bind spec to code as one pure resolution function (extract if not already pure) plus property-based tests generating random policies and comparing against model states. Done when TLC is green with documented counterexamples and a test fails if the `e00642f` bug is reintroduced. Code currently in `modules/loop/intercept_rules.py:250-295`, `modules/loop/guard.py:148-192`, `modules/loop/stores.py:1054-1081`; `tla/` has no `turbo`/`human_only`/`ask` model. |
| H2 | Loop liveness in `LoopLifecycle.tla`: `finish_plan` gated on the coverage frontier (`ec7c013`, `modules/loop/planner_agent.py:743-750`) is a termination argument, not only a gate. | Extend the model with explicit fairness: the loop terminates iff the frontier is closed or the budget is exhausted. Natural complement to `LeaseFencing.tla`. |
| H3 | Cosign verification guide (`docs/security-posture.md` gap 4): publish the keyless identity policy and operator verification commands. | Closes the trust chain already produced by `.github/workflows/publish-pypi.yml:61-69` (`cosign sign-blob --bundle`). Small, no new code surface. |

### Phase 1 — pin the target

| # | Hypothesis | Binding / done criterion |
|---|---|---|
| H4 | Hermetic external toolchain (`docs/security-posture.md` gap 1): pin compiler revisions under `external/.exploit/`, record flags, comparative rebuild in CI, extend SBOM to external artefacts. | Prerequisite for any serious audit: an audited target must not move. Partial precedent: `modules/beacon_mutation/sandbox_linux.py:129-143` `_build_metadata` records make/gcc version, git revisions and flags. |
| H5 | MCP authorization by tool group (`docs/security-posture.md` gap 3): groups (`recon-read`, `C2`, `exploit`, `admin`) built on the H1 algebra with the same deny-over-allow semantics, modelled in the same spec. | Hard dependency on H1; no second permission semantic to reconcile later. Extends `skills/lazyown_permissions.py:18-74`, `:167-233`. |
| H6 | SOCKS5 from `spec` to `native`: wire `modules/socks_proxy.py` onto the existing C relay in `external/.exploit/beacon/beacon.c:2843-3106` (and Go implant capability from `ac89bf8`), with an e2e gym test. | Detection artefact already exists (`docs/detection/socks_tunnel.sigma.yml`). Depth without new command surface; bind/auth/ACL from the Python spec must be honoured by the adapter. |

### Phase 2 — measurement, the project's own muscle

| # | Hypothesis | Binding / done criterion |
|---|---|---|
| H7 | JA3/JA4: stop simulating. `modules/c2_profile_engine.py:157-172` derives a hash from config, not emitted traffic; the C beacon uses WinHTTP. | Two honest exits: real shaping (uTLS in the Go implant, already present at `sessions/implant/implant_crypt.go:1907-1915`, bound to the configured profile), or passive measurement of the real fingerprint in the gyms against the configured profile with the published delta. The second fits the EDR oracle: a measurement task, not an evasion task. |
| H8 | `auto_pwn`: turn "partial coverage" into a measured quantity. | Coverage matrix in the style of the EDR matrix: rows = vectors verified in the gym, columns = atomic bridge preconditions/postconditions. "partial" becomes data, not an adjective. |
| H9 | Versioned catalogue of negative controls. 0.5.5 already requires them for retest (`99416c4`). | Make controls reusable and auditable; prefer `oracle_measured` rows whose verdict changes across versions/policies over rows that only confirm. |
| H10 | One native sleep obfuscation technique, on Linux. `modules/sleep_obfuscation.py:204-359` is 9 catalogue dataclasses with no emitter; `gen_beacon.sh` parses `--sleep-obfuscation` without substituting it. | Linux is the strong platform and Linux EDR gyms exist: implement one technique, measure it with the four oracle states, publish its detection artefact. Do not compete with Demon on Windows; measure on home ground. Promotion to `native` only after emission, test and detection are wired. |

### Phase 3 — the big rocks (need a fixed target first)

| # | Hypothesis | Binding / done criterion |
|---|---|---|
| H11 | Scoped external review: C2 + loop + permission core, not the 270 addons. After H1/H4/H5. | If commissioning an audit does not fit a hobby project, the realistic variant is structured review with the researchers who already analysed it (EQSTLab in `docs/audit-remediation.md`) or an academic formal-methods group for the `.tla` specs; H1 is the artefact that makes that review cheap and deep. |
| H12 | Protocol depth, the actual differentiator: rekey/ratchet for long dwell (keys are currently per-session) and an operator-signed tasking ledger on `tla/BeaconPlanLedger.tla` for multi-operator cryptographic attribution. | Coherent with the audit trail; novelty not present in the comparison table. |
| H13 | Finish the `do_*` -> lazyaddons migration with the parity harness as a ratchet: a counter that only decreases. | Equivalence demonstrated per migrated command, never "trust me"; registered alongside `scripts/check_freeze.py` and the claim lint. |

## Gap reconciliation (2026-12-24)

The 2026-12-23 gap audit above is retained as historical evidence; these rows
were closed on `dev` after it was written:

| Row | Current state | Evidence |
|---|---|---|
| L1 | CLOSED | scheduler/trigger/reporter/export stages wrapped in `_run_stage`; `stage_summary` in `TIMELINE_ACTIVITY_KINDS` (`tests/test_loop_stage_summary.py`) |
| L2 | CLOSED | `EngineCoreMixin._adaptive_worker_budget` bounds workers by frontier depth and `worker_cap` (`tests/test_loop_parallel_workers.py`) |
| L3 | CLOSED | `estimate_candidate_tokens` + `_rank_candidates` cost-first ordering under tight budget, also in `refine` (`tests/test_loop_planner_contract.py`) |
| L4 | CLOSED | done transitions require `_goal_contract_met`: every goal done and evidence-proven (`tests/test_loop_goal_proof.py`) |
| L5 | CLOSED | `LoopAudit.run_start` snapshots `rng_seed`, `limits` and `stages`; runner resolves and applies the seed (`tests/test_loop_audit.py`) |
| B4 | CLOSED | beacon command pause happens only between queued commands, with jitter and injectable pacer (`tests/test_beacon_loop_authorize.py`) |
| B5 | CLOSED | `_audit_round` mirrors `beacon_round` decisions into `loop_audit` (`tests/test_beacon_loop_authorize.py`) |
| A1 | CLOSED | `execute_candidate` gates success through `lazy_finalizer.decide` (`tests/test_auto_pwn_success.py`) |
| C1 | CLOSED | shared `build_scope_authorizer` wired through CLI recovery, retry, pivot, epochs, gym matrix and fallback (`tests/test_chain_authorize.py`, `tests/test_command_scope.py`) |
| C2 | CLOSED | `max_cumulative_step_sec` / `max_cumulative_step_tokens` skip remaining steps and suppress fallback (`tests/test_chain_v24_core.py`) |
| C3 | CLOSED | run-scoped `(run_id, step_id)` idempotency keys survive checkpoint step trimming (`tests/test_chain_v24_core.py`) |
| Security | CLOSED in dev | remaining CodeQL alerts from the main snapshot addressed: weak hashes migrated, LazyOwn Kyber DRBG moved from ECB to CTR, path containment annotated; detection kit grown to 8 Sigma + 8 Suricata rules; permission audit log hash-chained |

Still open: H4-H13 (hermetic external toolchain, group-level MCP authz, native
SOCKS relay adapter, JA3 measurement/binding, auto_pwn coverage matrix,
negative-control catalogue, native Linux sleep obfuscation, scoped external
review, rekey/tasking ledger, do_* migration ratchet) and the side-by-side
lazyc2/root-script extraction.


## 2026-12-24 implementation batch (partial, evidence-backed)

- H4 partial: `modules/toolchain_pins.py`, `external/toolchain.lock.json`,
  `scripts/toolchain_pins.py` (write/verify/sbom/compare) pin tool versions,
  flags, external repo HEADs; CycloneDX external SBOM and artefact compare
  tests in `tests/test_toolchain_pins.py`. Comparative rebuild in CI and
  downloading/rebuilding external repos remain open.
- H6 partial: `modules/socks_proxy_native.py` implements RFC 1928 CONNECT,
  RFC 1929 user/pass auth, ACLs and relay pumping over an injected connector
  (tested loopback in `tests/test_socks_proxy_native.py`); wiring the injected
  connector to the C beacon/Go implant relay channel remains open.
- H7 partial: `modules/ja3_measure.py` parses real captured ClientHello bytes,
  computes JA3 (GREASE filtered) and reports the configured-vs-measured delta
  (`tests/test_ja3_measure.py`); the Go implant now binds uTLS hello selection
  to `c2_tls.ja3_fingerprint_library` instead of randomizing
  (`tests/test_tls_profile_binding.py`).
- H8 partial: `modules/auto_pwn_coverage.py` builds measured per-vector
  precondition/postcondition rows and gaps from matrix runs
  (`tests/test_auto_pwn_coverage.py`); automatic population from gym runs is
  not wired.
- H9 done for reusable controls: `config/negative_controls.json` is versioned;
  `modules/loop/negative_controls.py` resolves templates and `Retester`
  consumes them with the legacy per-finding command still winning.
- H10 partial: `modules/linux_sleep_emitter.py` emits, compiles and runs a
  native Linux mprotect+XOR sleep mask with marker `LZ_SLEEP_MASK_V1`;
  `detection_kit/yara/lazyown_linux_sleep_mask.yar` covers it. Beacon build
  integration and gym oracle measurement remain open.
- H12 partial: `modules/key_ratchet.py` implements epoch rekey/message-key
  chains with stale-epoch and replay rejection; `modules/tasking_ledger.py`
  provides Ed25519-signed hash-chained tasking entries
  (`tests/test_long_dwell_crypto.py`). The ratchet is ported byte-for-byte to
  Go (`sessions/implant/beacon_protocol.go` + test) and to the portable C
  `lb2` libraries shipped by the external `beacon` and `blacksandbeacon`
  repos; `tests/test_protocol_ratchet_parity.py` pins the cross-language
  vector; the C side now also enforces strict base64, validated session ids,
  bounded HTTP responses and fail-closed curl pins. Wire-level epoch
  negotiation in the C2 route remains open.
- H13 ratchet implemented: `scripts/addon_migration_audit.py --ratchet`
  enforces non-increasing `convertible_remaining` and `thin_wrapper` floors
  from `config/addon_migration_ratchet.json`; new conversions were not added
  in this batch.
