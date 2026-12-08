# Public remediation matrix

Every externally reported finding, the commit-sized fix that closed it, the
regression test that locks it, and the version it shipped in. This is the
honest answer to "what did you actually fix", kept current instead of written
once after an audit.

Status values: `fixed` (implementation + regression test), `bounded` (claim
narrowed and documented, no implementation shipped), `open`.

| Finding | Class | Fix | Evidence (file) | Regression test | Version |
|---|---|---|---|---|---|
| Beacon HMAC verification shipped disabled | crypto / identity | Default flipped to `True`; guard on polling GET and result POST | `core/payload_schema.py`, `lazyc2.py` | `tests/test_beacon_first_checkin.py` | unreleased (dev) |
| Signing key was a published schema constant | crypto | Empty default + runtime `secrets` generation, legacy key rotated | `core/config.py`, `core/payload_schema.py` | `tests/test_security_hardening_v3.py` | unreleased (dev) |
| `/config.json` served without authentication | authz | Requires operator auth/session | `lazyc2.py` `get_config` | `tests/test_capability_honesty.py` | unreleased (dev) |
| Socket.IO handlers not uniformly authenticated | authz | Every handler requires `login_required` + `require_mfa_socket` | `lazyc2/terminal/glue.py` | `tests/test_capability_honesty.py` | unreleased (dev) |
| Auto linpeas/winpeas on every check-in | noise / opsec | Opt-in flags `auto_privesc_on_checkin`, `auto_discover_on_checkin` | `lazyc2/beacons/service.py` | `tests/test_beacon_first_checkin.py` | unreleased (dev) |
| First-checkin side effects repeated after a prune | state | Exactly-once marker decoupled from liveness | `lazyc2/beacons/service.py` | `tests/test_beacon_first_checkin.py` | unreleased (dev) |
| Privesc/pivot checks ran on the operator host | safety | Post-exploit commands run through a live target session or refuse | `modules/exploit_engine/target_io.py` | `tests/test_exploit_engine_target_io.py` | unreleased (dev) |
| Chain steps could execute an out-of-scope command | scope | `authorize=` callback gates every step/pre_check/verify | `modules/chain_runner.py` | `tests/test_chain_authorize.py` | unreleased (dev) |
| Chain checkpoint could wedge the loop when oversized | robustness | Bounded, valid-JSON progressive trim + unique run ids | `modules/chain_state.py` | `tests/test_chain_state_bounds.py` | unreleased (dev) |
| Loop stages failed silently | observability | `_run_stage` records status/error + `stage_summary` audit line | `modules/lazy_loop.py` | `tests/test_loop_stage_summary.py` | unreleased (dev) |
| Beacon loop queued commands without scope checks | scope | `filter_authorized` gate before every enqueue | `modules/beacon_loop.py` | `tests/test_beacon_loop_authorize.py` | unreleased (dev) |
| Beacon loop reported success for queueing alone | honesty | Evidence-graded verdict | `modules/beacon_loop.py` | `tests/test_beacon_loop_evidence.py` | unreleased (dev) |
| auto_pwn re-exploited after a crash | robustness | Per-target attempted set + checkpoint/resume | `modules/autonomous_exploit_engine.py` | `tests/test_auto_pwn_resume.py` | unreleased (dev) |
| auto_pwn trusted the caller for scope | scope | Internal `authorize=` gate, wired in CLI and MCP | `modules/autonomous_exploit_engine.py` | `tests/test_auto_pwn_authorize.py` | unreleased (dev) |
| README claimed "first"/"fileless" without proof | honesty | Superlatives removed or linked; capability matrix | `README.md`, `docs/capability-matrix.md` | `tests/test_capability_honesty.py` | unreleased (dev) |
| Native capabilities published without detection | doctrine | Detection artefact required per native row | `docs/detection/`, `modules/detection_map.py` | `tests/test_detection_map.py` | unreleased (dev) |
| Stale asset anchor drove every loop intent to a previous engagement's host, blocking the whole run | scope / data isolation | `_target_for` honors only anchors inside the task scope, else falls back to the task target | `modules/lazy_loop.py` | `tests/test_target_for_scope.py` | unreleased (dev) |
| WinBox Win11: CompressLoader stub fetched the stage but never produced a beacon, and the handoff rejected a live beacon whose id differed from the expected one | delivery / detection | `agent_beacon` stage delivers the verified `/s/beacon.exe` through the guest agent under the expected client id; `_beacon_checkin` accepts a live target beacon | `modules/lazy_handoff.py` | `tests/test_handoff_agent_beacon.py` | unreleased (dev) |
| Deterministic loop steps used a stale asset anchor, so recon commands targeted the previous engagement's host and were scope-blocked | scope / data isolation | `_steps_for` resolves the target through the scope-validated `_target_for` | `modules/lazy_loop.py` | `tests/test_target_for_scope.py` | unreleased (dev) |
| A live `winbox_guest_agent` shell was not published to the outcome bus, so the handoff sink never fired from the terminal fallback | wiring / handoff | terminal fallback adopts and publishes the guest-agent shell before running auto_pwn | `modules/loop/engine_verdict.py` | `tests/test_target_for_scope.py` | unreleased (dev) |
| A model error-reply degraded to the next model after a single attempt; only exceptions were retried | LLM resilience | `LlmPool.complete` retries the same member `LLM_MEMBER_RETRIES` (3) times with exponential backoff before failover; empty/error replies now count as retryable | `modules/lazy_loop.py` | `tests/test_llm_member_retries.py` | unreleased (dev) |
| The console went silent for minutes while the goal was decomposed and the target preflighted, before the milestone panel started | UX / observability | explicit status lines plus a heartbeat during task creation and preflight | `modules/lazy_runner.py` | manual (visible in the run) | unreleased (dev) |

## How to update

1. Add the row when a finding is opened or a claim is changed.
2. Fill `Evidence` and `Regression test` before claiming `fixed`.
3. Set `Version` to the release tag that first shipped the fix.
4. `bounded` rows must link the document that narrows the claim.

The self-red-team job (`.github/workflows/self-red-team.yml`) runs the claim
lint and the crown-jewel regression suites weekly so this table cannot drift
from reality unnoticed.
