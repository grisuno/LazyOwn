# LazyOwn Test Suite

Risk-based production suite. The 553-file historical corpus was reduced to
769 focused test files (about 11,000 tests) so every file protects a live
contract instead of mirroring implementation details.

## Tiers

| Tier | Scope | Default |
|------|-------|---------|
| Core contracts | crypto, credentials, keyring, schema, scope, auth, CSRF, subprocess ratchet | yes |
| C2 and beacon | credentials, key affinity, handoff, relay, e2e, BOF delivery | yes |
| Chains and atomic | registry, runner, lint, rendered exploit commands, relay oracle | yes |
| Loop and orchestrator | leases, tokens, termination, evidence, outcome bus, FSM | yes |
| CLI and data | command registration, aliases, DB, world model, kill-chain | yes |
| Gates | chain lint, render snapshot, placeholder coverage, contract manifest | yes |
| Smoke and lab | real C2 process, WinBox, BOF desktop | `-m smoke` / explicit |
| Mutation | curated `tests/run_mutation_*.py` probes | `scripts/mutation_gate.py` |

## Commands

```bash
pytest -q
pytest -q -m "not smoke"
pytest -q tests/test_chain_lint.py tests/test_rendered_commands.py
pytest -q tests/test_world_model_key_rotation.py
python scripts/mutation_gate.py --all
```

## SDD

Specifications live in `specs/`. Contract tests pin public behavior and
artefact contracts. `tests/contract/test_suite_homologation.py` keeps the
suite naming, markers, deploy gate, and mutation runners honest.

## TDD

Every fixed defect ships with a regression test. High-value examples:

- `test_rendered_commands.py` catches unresolved exploit placeholders.
- `test_chain_lint.py` catches unsafe `when` precedence and unknown tokens.
- `test_payload_schema.py` pins hostname, IP, URL, and trailing-dot vectors.
- `test_world_model_key_rotation.py` proves state survives key rotation and
  is never overwritten when undecryptable.
- `test_campaign_events.py` / `test_chain_failure_events.py` pin SQLite trigger
  storage, the `event` trigger kind, chain failure/fallback events and catalog
  matching; `test_campaign_cron.py` pins persistent cron schedules, claims,
  executors and the scheduler ticker.
- `test_loop_swarm_claims.py`, `test_loop_swarm_eligibility.py`,
  `test_loop_swarm_roles.py`/`_integration.py`, `test_llm_pool_slots.py`,
  `test_loop_swarm_backpressure.py`, `test_swarm_serving_docs.py` pin the
  flag-gated swarm substrate (claims, fact eligibility, roles, slots,
  backpressure, serving presets).
- `test_plan_contract_backchain.py`, `test_risk_budget_hard_pacing.py`,
  `test_falsifier_distinct_challenger.py`, `test_manual_provenance.py`,
  `test_benchmark_baseline_presets.py`, `test_queue_ack_shared.py`,
  `test_verb_policy_public.py`, `test_spawn_new_session.py`,
  `test_planner_scenario_priors.py` pin the Phase 6/7 hardening contracts.
- `test_credential_probe.py` pins unverified `credentials.txt` validation in
  `auto_populate` and secret-safe probes; `test_bloodhound_command.py` pins
  canonical BloodHound command/repair and SDK wiring.
- `test_llama_prefer.py` pins local llama.cpp priority over Groq across
  pool ordering, task chains, code-mode selection and trust filtering.
- `test_world_model_compact.py` pins the deterministic compact full world
  model, prompt injection and the `world_model_query` navigation tool;
  `test_loop_console_loop_surfaces.py` covers the `/loop` events, cron and
  world pages plus CSRF-guarded APIs.
- `test_c2_keyring_kdf.py` and `test_crypto_keyring_quiet.py` pin the
  at-rest key hierarchy and log behavior.

## BDD

Behaviour scenarios state Given, When, Then in docstrings. `bash
scripts/test_bdd.sh --all` runs the BDD gate.

## Mutation

`scripts/mutation_gate.py` runs curated fault injectors against the
security, chain, C2, and oracle surfaces. A survivor means the suite is
too weak; it is a release blocker, not a styling issue.
