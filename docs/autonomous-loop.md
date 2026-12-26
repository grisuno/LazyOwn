# Autonomous Loop

The LazyOwn autonomous loop is the orchestrator behind `auto_loop` and
`lazy_loop`: one command drives a full engagement round by round, with
every step persisted, auditable and reversible. It is a LazyOwn-native
reimplementation: no external branding, no hidden state.

## Quick start

```bash
auto_loop --target 10.10.10.5 --rounds 6 --workers 2 "gain initial access"
lazy_loop --task t0001 --view          # resume a task in the live worker monitor
lazy_view t0001                        # attach the monitor from another terminal
lazy_orchestrator                      # admin console for the loop core
```

`Ctrl+C` cancels in place: running children are killed, shell sessions
are closed, the task is paused and everything is resumable with
`lazy_loop --task T`. `qa`, `exit`, EOF/Ctrl+D and `atexit` run the same
teardown.

## Loop Console (C2)

Open `/loop` in the C2 for the operator console: task board, task detail
tabs (overview, graph, coverage, findings, intercept, sessions, report),
findings explorer with retests, traffic browser, asset graph, agent
prompt/wrap-up editor, LLM pool health, intercept approvals, operator
chat with hint/intent/goal steering, side questions and the tool
catalogue. It is Flask/Jinja + vis-network and delegates to the same
engine and stores as the CLI. See [`loop-console.md`](loop-console.md).

`loop_engine` in `payload.json` selects `harness` (default) or `classic`.

## Windows handoff: CompressLoader

When a Windows foothold triggers the two-stage handoff, the stage-1
`loader4.exe` must reach the plain-HTTP `/s/` listener (the loader cannot
speak TLS), carry the lab anti-analysis flags, and decode a stage whose
SHA-256 matches the hash embedded in `stub.exe`. The handoff now:

- prefers `c2_bind_address` for the stage URL and falls back to the route IP;
- starts the HTTP stage listener on fetch failure and retries with
  `curl.exe`, then `Invoke-WebRequest`;
- forces a rebuild when `loader4.exe` is older than `loader4.c` or lacks the
  `LZ_PEB_RDGSBASE` / `LZ_ALLOW_VM` markers (lab builds);
- sets the `AA_SKIP_*` runtime flags and launches the loader with
  `-NoNewWindow` (the hidden-window launch does not run in the WinRM
  session);
- uses `cryptography`/`Cryptodome` when `Crypto` is unavailable for
  `crypter.py`, and encodes `beacon.enc` **after** the UPX patches so the
  embedded stage hash matches;
- the stage-2 dropper spawns the beacon with
  `CREATE_BREAKAWAY_FROM_JOB | DETACHED_PROCESS` so it survives the WinRM
  job.

The loader and the beacon stubs resolve the PEB without the deterministic
`mov gs:[0x60]` signature: `rdgsbase` first, then a stack-fingerprint page
walk (`lz_find_peb_gs_free`). Tests:
`tests/test_compressloader_handoff.py`.



## Pipeline stages

Each round invokes the same ordered chain; every stage has an explicit
firing condition and can be enabled or disabled at runtime from the
`lazy_orchestrator` Pipeline tab (persisted under `payload.json` ->
`orchestrator.stages`):

| Stage | Fires when |
|-------|------------|
| `enrich` | every round: first untested scoped assets, 300s cooldown per asset |
| `scheduler` | every round: interval, service, task_create and timeout triggers |
| `planner` | every round unless paused, expired or over budget |
| `workers` | every round while open intents exist (up to `--workers`) |
| `traffic_ingest` | every round while the recorder proxy is on |
| `retest` | every round, up to 3 pending findings |
| `reporter` | every round when a background report draft is ready |
| `compact` | every planner round; threshold and cooldown gated |
| `intel_sync` | throttled every 15s; forced on terminal status |
| `wrapup` | on exhausted or timeout status |
| `archive` | on terminal status |
| `report` | on terminal status when findings exist |
| `notify` | on finding creation and terminal status |
| `ai_bus` | every activity line except raw stream kinds: publishes to the unified event bus and Hive Mind |
| `detection_oracle` | before every executed command: oracle probability written into the traffic log |
| `opsec_gate` | before every executed command, alongside `detection_oracle`: pre-execution noise gating (allow/warn/confirm/block) |
| `rl_feedback` | after each LLM reply, each executed command and at terminal: MoE/RL outcome learning |
| `swan_ensemble` | planner step when enabled and SWAN experts are available (off by default) |
| `llm_stream` | every pool and agent LLM call: model deltas appear as throttled `[stream]` activity lines |

## Local Qwen optimization

The loop is tuned for a local quantized Qwen model served by llama.cpp while
keeping cloud legs as failover. `modules/local_llm_profile.py` is the single
runtime profile (context/prompt/response/reserve token budgets, slots,
sampling, `enable_thinking`, quantized KV cache, batch/thread/GPU layers and
scheduler queue timeout); `scripts/lazy_llamacpp_serve.sh` reads its
`server_flags()` output so the server and client budgets stay matched.

- `modules/loop/prompt_builder.py` assembles stable-prefix-first,
  priority-packed prompt blocks under the resolved token budget, omitting
  low-priority blocks by name instead of slicing commands or citations.
- `LlmPool.complete` records per-member latency, queue time, token estimates,
  attempts and fallback usage through `modules/loop/llm_metrics.py`, and
  acquires local slots through the priority scheduler
  (`modules/loop/llm_scheduler.py`).
- `LlamaCppModel` sends profile sampling/thinking settings and `LLMClient`
  honours the caller's `max_tokens` and temperature for local calls.
- Offline replay benchmarks and context telemetry stay the acceptance gate
  for prompt/budget changes; safety preflight and deterministic fallbacks are
  unchanged.

## Auto verbs registry

The loop can propose and execute the `auto_*` family (`auto_pwn`,
`autopivot`, `automsf`, `autoblody`, `auto_populate`, `pyautomate`,
`exfil_auto`) plus any operator-defined verb. Manage them from the
`lazy_orchestrator` Verbs tab: `space` toggles, `a` adds a custom verb,
`d` deletes a custom verb or disables a built-in one. Overrides live in
`payload.json` -> `orchestrator.auto_verbs`.

A custom verb is any shell command; declare its keywords so the planner
can propose `auto <verb> <target>` when the goal or findings match. The
Verbs tab opens a searchable picker over every auto verb and every shell
command, so the verb name is selected instead of typed:

```
lazy_orchestrator        # Verbs tab -> a -> search command/verb -> configure keywords
```

## Playbooks tab

`lazy_orchestrator` owns the YAML playbooks under `playbooks/`:

- the table lists every `*.yaml`/`*.yml` file with its shape (`apt` or
  `plan`), step count, phases and validation state;
- the detail pane previews the YAML;
- `a` creates a new APT playbook from a template, `e` edits the raw YAML
  in-place with validation before saving, `d` deletes after confirmation;
- `r` reloads the table after editing files outside the TUI.

All writes are validated and atomic; the table never hides an invalid
file, it flags it instead.

Execution binds the payload `rhost` to the intent target for the
duration of the verb (under a lock), restores it afterwards, and runs
loop-side children with stdin detached so sudo prompts can never hijack
the terminal.

## Loop guardrails

The worker normalizes every model-proposed command before execution:

- absolute paths to shell verbs are reduced to the verb
  (`/usr/bin/lazynmap` -> `lazynmap`);
- invalid nmap port slots are repaired (`nmap -sV -p <target>` ->
  `nmap -sV <target>`) and a missing target is restored;
- duplicate steps for the same intent are dropped.

Kill-chain phase changes advance only the host that produced the
outcome (`advance_phase(..., host=...)`); unrelated or stale world-model
hosts are never marked `exploited`/`owned` by a global phase change.

Open ports from a scan are assets, not findings. The retester never
replays long-running scanners (`nmap`, `masscan`, `gobuster`, `ffuf`,
`nikto`, `nuclei`, ...): such findings become terminal `inconclusive`
instead of triggering another full scan every round. The stall watchdog
derives its warning/dump thresholds from the configured verb timeout, so
a long but bounded scan is not reported as a dead loop.

## Adaptive guardrails (`modules/loop_guardrails`)

Four stdlib-only primitives ride along on every worker round. They only
recommend and observe: none of them blocks a command outright.

- **Repeat detector**: a sliding window over the last five executed
  commands. When the window fills with one identical command, the worker
  emits a `stalled` activity line, settles the intent and returns
  control to the operator instead of burning rounds in circles.
- **EDR-aware pacer**: watches per-command wall clock and output
  anomalies (latency over 30s on scans, `connection reset` / `timed
  out` markers). Level 1 inserts a 2-5s quiet period between steps and
  downgrades noisy verbs (`nmap -sS` -> `nmap -sT -T2`); level 2
  extends the quiet period to 5-15s and demotes `-A`/`-T4` scans. The
  score decays once per completed step, so calm operations stay calm.
- **Target limiter**: a semaphore capping how many distinct targets
  hold a live worker slot (default 3). Per-thread re-entrant, so one
  worker sequencing many commands against one target never blocks on
  itself. The multi-target runner uses the same limiter.
- **Vector fact memory**: after every successful step the worker embeds
  a `command :: output` digest into a task-scoped TF-IDF store under
  `sessions/lazy/vector_facts_<task>.json`. Before asking the LLM for
  step suggestions it retrieves the facts most similar to the current
  goal/intent/target, so the prompt carries relevant history instead of
  the whole transcript. No vector store, no embedding service.

### Spray burst cap and detection budget

Two opt-in limits extend the guardrail set:

- **Spray burst cap** (`orchestrator.limits.spray_guard_enabled`,
  `spray_max_attempts`, `spray_window_sec`): a per-target sliding window over
  spray-like commands (`hydra`, `netexec`, `kerbrute`, explicit password-spray
  markers). It is **off by default** so ordinary enumeration that happens to
  reuse those tools is never throttled; when armed, a full window refuses the
  attempt before it runs and an observed account lockout blocks that target for
  the rest of the process.
- **Detection budget** (`orchestrator.limits.detection_budget`, zero =
  off): the planner charges each candidate's oracle probability and demotes
  candidates once the round budget is spent, so a noisy plan cannot crowd out
  quieter paths.

### Reference corpus and replay benchmark

`refcorpus` reads a local-only telemetry corpus from the configured gym
storage root, normalises events, aggregates relative alert priors and can
replay recorded command outputs through the loop without executing anything.
Durable artefacts stay on that root; `sessions/reference-corpus/` holds only
rebuildable scratch. See [`reference-corpus.md`](reference-corpus.md).

`refcorpus bench --replay <file>` runs `auto_loop` with the `reference-bench`
profile: network stages, proxy, C2 and operator intercepts are off, the
executor is the recording, and store/audit/RL paths are isolated per run. It
writes comparable `reference-metrics/v1` documents and diffs them against a
local baseline.

## Multi-target runs

One loop per target, capped concurrency, one summary:

```bash
cat scope.txt
# 10.10.10.5
# 10.10.10.7        # comments and blank lines are skipped
auto_loop --targets-from-file scope.txt --max-concurrent 3 "gain initial access"
```

Each line is validated (IPs, CIDR or hostnames), deduplicated and capped
at 16 targets. `--max-concurrent` (default 3) limits how many targets
are active at once so the operator uplink is never saturated; every
target gets its own task and the final summary reports per-target
results.

### Multi-target `auto_pwn` and C2 credential fallback

`auto_pwn` accepts the same multi-target shape as the loop: positional
targets or `--target` with comma/space-separated hosts
(`split_auto_pwn_targets` in `cli/commands/pwn.py`). Every host is
scope-checked before `_run_auto_pwn_target` runs; out-of-scope hosts are
skipped, never attacked, and the command ends with a roll-up summary
(`attempts`, `shells`, `shell`, `error` per target). Each target first runs
the live OS probe ([`docs/os-inference.md`](os-inference.md)) and a lab preflight so a stopped
gym container cannot be reported as a success.

Authenticated C2 calls retry on `401` with an ordered credential pair list
from `modules/bof_delivery.operator_auth_pairs`: the `payload.json` C2 pair
first, the live `sessions/c2_lab.json` pair second. `_authed_c2_call`
applies the retry to queueing, dashboard, last-seen and reachability, so a
credential rotation does not break beacon delivery mid-chain. If no pair is
accepted, the operator gets a C2 restart hint instead of a silent failure.
Tests: `tests/test_auto_pwn_multi_target.py`, `tests/test_bof_delivery.py`.

## Lateral movement

Once the primary target has a proven foothold (a confirmed shell/session
finding **in this engagement**), the planner's lateral branch wakes up
(`Planner._lateral_candidates`) and proposes host-bound movement from
world-model evidence, ordered by yield:

1. **Docker daemon escape** — an open 2375/2376 port becomes
   `docker -H tcp://<ip>:2375 run --rm -v /:/mnt ...` with a `NO_PROXY`
   prefix so the recorder proxy never intercepts the daemon connection.
   Priority 11: the docker escape and the side-host scan outrank every
   ordinary candidate (which cap at 10).
2. **Credential spray** — `crackmapexec smb|winrm|ssh|mssql|rdp <host>`
   with the strongest credential: host-bound first, then payload
   `start_user/start_pass`, then world-model creds. NTLM hashes use
   `-H` where the protocol allows them; SSH hashes are skipped. Secrets
   are `shlex.quote`-d and every host is re-validated through
   `scope_allows_target` (asset gate → protected suffix → task scope →
   lab default) — a public or out-of-scope host logs `lateral-skip` and
   is never touched.
3. **Side-host discovery** — an in-scope host with no world-model
   services gets one `run action: lazynmap <ip>` proposal followed by
   `auto_populate <ip>`. When `lazynmap` needs the tty it does not have,
   the capability registry downgrades to a plain nmap connect scan over
   the lateral port list and writes `sessions/scan_<ip>.nmap.xml` so
   `auto_populate` can ingest it.

The loop refuses to stop on a "move laterally" goal until a scoped side
host carries finding evidence from **this run**: the stop gate
(`_engagement_decision`) and the verdict (`_evaluate_goal`) both check
the task graph findings and the per-engagement findings ledger for a
confirmed row referencing a side IP (rows inherited from an earlier
campaign are filtered by `recorded_at >= runtime.started`). The audit
trail records the decision either way: `pentest-stop` (continuing),
`pentest-decision` (lateral goal satisfied) and `lateral-skip`
(per-host scope rejection).

Verified end to end (`auto_loop`, MS2 + a docker:dind target with an
open daemon): foothold on the MS2 → `run action:` docker-escape intent →
`uid=0(root)` on the dind → beacon handoff dispatched for the side host
→ `pentest-decision` → verdict `achieved`, coverage 100%.

## Observability


Every step is narrated live on the terminal and persisted:

- `[kind] worker: text` activity lines: claims, planner wakes, LLM
  calls/replies/retries, guard decisions, steer, jobs, shell sessions,
  findings, intel sync;
- heartbeats every 15s with tools/results/idle counters;
- a stall watchdog: a warning after 45s without activity and a full
  thread-stack dump to stderr at 120s, so a runaway loop is visible and
  killable;
- `lazy_view` for the split-pane monitor and `lazy_orchestrator` for the
  admin console.

## Configuration

`config/orchestrator.yaml` is the default source for profiles, pipeline
stages, numeric limits, budgets, the default chain/playbook and outcome
sink toggles. `payload.json` keeps runtime overrides under
`orchestrator`; an override always wins. The shipped profiles are
`default`, `stealth`, `lab` and `gym`.

```bash
lazy_loop --profile gym --target 172.17.0.2 "root the gym"
auto_loop --profile stealth "map the perimeter"
```

`lazy_orchestrator` exposes the Profiles tab: Enter or Space activates
one profile, and the Config tab keeps editing the payload knobs the
runner reads (heartbeat seconds, verb timeout, agentic flags, NOA
archiving, proxy settings, agent backend).

The **Pacing tab** groups every `orchestrator.pacing` knob in one place:
`enabled`, `jitter_pct_min`/`max`, `max_delay_sec`, `round_sleep_sec`,
`sleeper_windows` (`HH:MM-HH:MM`, comma-separated quiet windows) and
`edr_pause_ranges` (`level:low-high`, comma-separated). Every field is
validated and persisted through `orchestrator_config.set_pacing`, so the
payload, the active profile and the loop's `EdrPacer`
(`modules/loop_guardrails`) stay consistent; malformed windows or
inverted ranges are rejected, never silently coerced. The same knobs are
scriptable with `lazy_pacing list` / `lazy_pacing set <key> <value>`
(including `lazy_pacing set sleeper_windows 22:00-06:00,12:00-13:00`).
Because the `ChainRunner` paces between every step from this config, an
`apt_chain` run — including a synthesised technique chain — inherits the
configured jitter and sleeper windows between techniques.

Additional per-run flags:
`--profile`, `--rounds`, `--workers`, `--timeout`, `--step-delay`,
`--targets-from-file`, `--max-concurrent`, `--no-bootstrap`, `--view`,
`--plain`, `--skills`, `--lab`/`--gym`, `--dry-run`, `--experiment` and
`--confirm-destructive`/`--no-confirm-destructive`.

### Skill packs, action tools and destructive confirmation

Skill packs (`modules/loop/skills.py`) are ordered web → credentials →
pivot → postexp → AD → beacon → labs → research; the selected subset is
persisted per run and exposed in CLI, Flask, GUI and TUI. Worker action
tools live in `modules/loop/action_tools.py` (`skill_plan`,
`experiment_record`, `capture_flag`, `install_tool`, pivot helpers and
beacon helpers including `beacon_deploy` wrapping
`lazy_handoff.maybe_beacon_handoff`). They never bypass the guard:
beacon deploy/tasking still runs scope, deny, sudo and guard preflight and
installs remain allowlisted. Destructive commands that reach the confirm
stage can be auto-approved only when `orchestrator.confirm_destructive`
is false (default true; per-task launch context overrides; deny never
bypassed). `--dry-run` resolves the run plan without executing.

Explicit `--rounds` and `--workers` win over the profile. Without them,
the active profile supplies both values.

## Gym administration

The Gyms tab manages the YAML gym catalogue under `gyms/` and the active
runs persisted in the world model. Space starts the selected gym when it
is idle and stops its active runs when it is running; `a`, `e` and `d`
create, edit and delete definitions. Runs keep stable ids (`gym0001`), so
`gym status <run_id>` and `gym stop <run_id>` work from any session.
A shell opened with `atomic_shell` is engagement context, not a gym run;
scoring starts only with `gym start`.

```bash
gym status                 # every active gym with run ids
gym stop                   # stop all active gyms
gym stop gym0001           # stop one run
gym stop first_implant     # stop every run of one gym
```

See [`metasploitable-gym.md`](metasploitable-gym.md) and
[`../specs/gym_registry.md`](../specs/gym_registry.md).

## Artifacts and audit trail


Everything lands under `sessions/lazy/`:

| File | Content |
|------|---------|
| `activity_<task>.jsonl` | every step with worker, kind, text, tool_use_id |
| `traffic_<task>.jsonl` | every command with output, digest and truncation flag |
| `guard_audit_<task>.jsonl` | allow/ask/deny decisions correlated by tool_use_id |
| `intercept_<task>.json` | pending approvals and their decisions |
| `exp_<task>.json`, `assets.json` | exploration and attack graphs |
| `evidence_<task>.json`, `drafts_ready_<task>.json` | evidence vault and reporter drafts |
| `report_<task>.md/json/csv` | findings reports |
| `archive_<task>_<ts>.json` | terminal snapshot for restore |

Each round (throttled) and each terminal status, the loop fuses its
output into the world model, the findings lifecycle, `objectives.jsonl`,
the traffic recorder index and the C2 board via `lazy_bridge.sync_all`,
so logs become information and information becomes intel without manual
steps.

## AI stack integration

The loop is wired to the framework's AI stack through one bridge
(`modules/loop_ai_bridge.py`); nothing is reimplemented:

- every meaningful activity is published to the unified event bus
  (`sessions/events.jsonl`) and stored in Hive Mind episodic memory
  (`ai_bus` stage);
- the detection oracle annotates each executed command with a detection
  probability and Sigma rule names, recorded in the traffic log and the
  activity stream (`detection_oracle` stage);
- `modules.opsec_scorer.OpsecScorerV2` gates each command on noise before
  it runs: `block` short-circuits the step, `confirm` routes it through
  the same intercept queue as a Guard `ask`, `warn` only annotates the
  activity stream, recorded in the traffic log as `opsec_noise`
  (`opsec_gate` stage);
- the MoE router proposes the preferred expert for the LLM chain and
  the RL trainer learns from outcomes: per-reply for the pool, per-command
  for executed steps (did it run), and per-intent for decision quality
  (did it persist a fact or finding, scored 0.0/0.5/1.0, keyed by the
  intent's tool class). The decision-quality signal is a closed loop:
  the planner reads each candidate's learned class yield back through
  `tool_class_yields` and re-weights its priority, so classes that stopped
  producing intel are demoted in `Frontier` claim order and classes that
  keep producing are boosted — list order is untouched, only priority
  (`rl_feedback` stage);
- SWAN can produce the planner reply as an ensemble when enabled
  (`swan_ensemble` stage, off by default).

All of these are stage toggles in the `lazy_orchestrator` Pipeline tab,
so an operator can disable any of them without touching code, and an
unavailable dependency degrades to a no-op instead of failing the loop.

### Local model gate and prompt cap

When the serving leg is llama.cpp, calls pass through
`modules.local_llm_gate`: a cross-process slot gate that keeps the loop and
offline batch jobs from oversubscribing a server started with a fixed `-np`.
`orchestrator.local_llm.slots` must match the server; `prompt_chars` caps the
loop prompt independently of the much larger offline batch cap.

### Token streaming

With `llm_stream` on, pool replies and agent turns stream token deltas:
the terminal shows throttled `[stream] model streaming... N chars` lines
while the reply is generated, and agent reasoning models surface their
thinking as one `[agent-think]` activity line. A backend without
streaming support silently falls back to the plain completion path.

### Long-lived workers

Worker identities and their persistent bash sessions survive across
rounds: the engine keeps one `Worker` object per slot, rebinds it to the
fresh graph/log views each round and closes it only when the run ends.
Resume, steering, background jobs and intercept approvals therefore keep
working on the same worker across the whole run.

### Command hygiene

Before a step runs it passes three filters: the sanitizer retargets
foreign hostnames to the intent target (and repairs target-less scans
such as `nmap -p 75`), foreign IP literals stay as-is so the scope
enforcement blocks them, and a task-wide dedupe drops commands already
executed under another intent. Tools that abort because passwordless
sudo is unavailable are marked `[block]` skipped instead of failing the
step, and `lazynmap` itself detects the unattended run (`LAZYOWN_AUTONOMOUS=1`) and exits cleanly instead of trying to prompt, while interactive sessions still get the normal sudo password prompt.

### Evidence package

At terminal status the `archive` stage also freezes a hash-manifested
zip (`sessions/lazy/evidence_<task>.zip`) with the task registry,
exploration graph, activity trace, tool traffic, rendered report and the
proxy traffic archive. `lazy_evidence package <task>` rebuilds it on
demand, `lazy_evidence search <query>` queries captured bodies through
the trigram full-text index (matching mid-token strings such as API
keys and hashes), and `add`/`list`/`verify`/`gc` manage the
per-finding evidence vault.

## Cancellation and teardown

- `Ctrl+C` during a run: children killed by process group, task paused,
  state saved, terminal restored;
- `qa`, `exit`, EOF/Ctrl+D and process `atexit`: `shutdown_loop_runtime`
  kills tracked child processes, closes persistent shell sessions,
  pauses running/queued tasks, stops the recorder proxy and releases
  wake waiters; the same paths encrypt session files protected by
  `cli/auto_crypto.py` when an operator credential exists, and print a
  visible warning when encryption is skipped;
- resume at any time with `lazy_loop --task T` or `lazy_view T`.

## Troubleshooting

- No output after start: check `activity_<task>.jsonl`; the stall
  watchdog will dump thread stacks if the loop is wedged.
- `lazynmap` needs sudo: authenticate once (`sudo -v`) before the run;
  loop-side children run without a tty by design. Interactive commands
  you type yourself are unaffected: the normal shell keeps the operator
  terminal, so sudo prompts work as always.
- Session encryption did not run at exit: it requires the operator login
  or `LAZYOWN_MASTER_PASSWORD`; the reason (no credential, no protected
  files, failure) is printed on exit.
- A stage floods the log: disable it from the Pipeline tab while you
  investigate; re-enable when done.
- Worker suggestions look wrong: inspect `[llm]` activity lines and pin
  skills or hints (`lazy_hint`, `lazy_steer`, `lazy_agent` for the main
  agent).

## Retry and resume

A chain, loop or orchestrator run that dies mid-flight never has to be
restarted from zero. The `retry` command re-launches only the steps that
did not finish, writing a checkpoint under `sessions/chains/` first.

```text
retry status                        # list unfinished chains (newest first)
retry status 5                      # cap the listing
retry chain <name>                  # resume one chain, skipping done steps
retry chain <name> --var key=value  # adjust the config of the rerun
```

Elevated steps need root (sudo). Passing `--sudo` arms an askpass helper:

```text
retry chain <name> --sudo
```

The decision is intentionally loud: the CLI prints a destructive-steps
warning and waits for `YES` before arming anything (`modules/retry_session.py`).
Secrets live in the helper's session directory with `0700/0600` permissions
and are removed on `retry status` cleanup. The same gate applies to
`retry loop <task>` relaunches. `apt_chain` offers this exact line after a
failing run, and `lazy_runner` ends a loop with the same offer.

## Chain distillation

One finished (or partially finished) loop trace is reusable:

```text
chain_distill t0123                 # dry report: kept, dropped, suggested name
chain_distill t0123 --json          # machine-readable report
chain_distill t0123 --write         # validate and write chains/<name>.yaml
chain_distill t0123 --all           # include dropped rows in the listing
```

Output chains are plain `ChainRunner` YAML — run them again with
`apt_chain <name> <target>` or schedule them as playbooks. Implementation:
`modules/chain_distill.py`; CLI in
`cli/commands/command_and_control.py`.

## Blindspot reviews and the deviation ledger

Two sapper-v2-derived contracts keep the loop honest about what it does not
know and about how its plan actually moved:

- **Blindspot review** (`modules/lazy_blindspot.py`, command
  `lazy_blindspot [--task T]`): one LLM pass over the task goal and bounded
  graph context that asks what the campaign is overlooking. Every finding
  becomes a `[blindspot/<risk>]` hint through the same path `lazy_hint`
  uses, so the planner reads it next round. Off by default — enable with
  the payload flag `loop_blindspot_enabled`; the loop then reviews at most
  once every ten rounds and only when the planner proposed nothing new.
  Reviews never mutate goals or intents.
- **Deviation ledger** (`modules/lazy_deviations.py`, command
  `lazy_deviations [scope] [--limit N] [--md]`): an append-only
  planned-versus-actual ledger in `sessions/lazy/deviations.jsonl`. The
  loop sanitizer records every command it repaired, the `apt_chain`
  replanner records inserted steps, rebound variables and skip-rest
  decisions, and finished loop handovers surface the recent notes in the
  successor playbook (`lazy_handoff`). Scope keys: `loop:<task_id>` and
  `chain:<name>:<run_id>`.

## Fleet commander

Several loop tasks alive at once need an allocator, not just a drain
queue. The fleet commander (`modules/lazy_commander.py`, command
`lazy_commander [--minutes N] [--slices N] [--workers N]`) runs a
slot-clock allocation round over every active task:

1. Read the board (`lazy_fleet list` shape: status, pending intents,
   facts, findings, slices already spent).
2. One LLM pass picks the next slice — `work` (slice on a task),
   `hire` (slice with extra workers), `fire` (pause a stalled task) or
   `stop`. The board content is fenced as UNTRUSTED data, same as the
   blindspot prompt.
3. Without LLM members (or with unusable replies) it falls back to
   least-worked-first fairness: fewest slices spent, stalest activity
   first.
4. Guardrails: an explicit `accepted:false` reply counts toward a
   three-strike no-op limit; targets paused this round stay out of the
   pool even if the board still lists them; the wall-clock deadline and
   the slice cap both end the round.

It spends slices and pauses work only — it never edits goals, scope or
tasks, matching the levers an operator already has by hand.

## Adaptive chain execution

Three schema fields make `apt_chain` self-recovering; all optional,
backwards compatible with v1/v2 files:

> The autonomous loop's chain runs (`chain_loop`) always carry the
> LazyAdaptive replanner, so a loop-driven `apt_chain <name>` step also
> gets the failure-verdict fallback alternatives for free.

- **`parallel: true` (per step)** — consecutive parallel steps execute
  concurrently through a thread pool and the runner waits for the whole
  group before the next sequential step. Typical use: independent scans
  of different ranges. Parallel steps cannot capture output or declare
  `on_fail`/`on_success` branches (the registry rejects the file), and
  a failed parallel step aborts the chain unless it sets
  `continue_on_error: true`.
- **`pre_check: "<command>"` (per step)** — runs a cheap predictor
  before the real command (any executable, including an
  LLM-backed verb). A non-zero exit or error skips the step with reason
  `pre_check failed: ...` instead of burning its retries against a
  target that is plainly not ready (`check if port 445 is open`).
- **`fallback: <chain_name>` (per chain)** — when the primary chain
  finishes failed, the fallback chain runs automatically with the same
  tokens and run id; its outcomes merge into one
  `ChainRunResult` (`fallback_used`, `fallback_depth` in JSON mode).
  Depth is capped at one hop and a chain cannot name itself as its own
  fallback, so fallback loops are impossible. A `total_timeout` budget
  carries over: when it is exhausted, the fallback is skipped instead
  of overrunning the engagement.

```yaml
name: apt_generic
version: 2
fallback: apt_generic_quiet
steps:
  - id: scan_smb
    run: nmap -sT -p 445 {target}
    pre_check: ping -c1 {target}
  - id: scan_web
    run: nmap -sT -p 80,443 {target}
    parallel: true
```

- **LLM recovery on repeated failure** — with `apt_chain ... --replan`,
  a failed run hands the model the objective, the steps that already
  succeeded and the failed steps with their last errors; the model
  proposes up to three alternative commands that run immediately as a
  `continue_on_error` recovery chain. Without a configured LLM pool the
  flag degrades to plain failure output — never an execution error.
  Together with `--continue` (every step continues on error) and the
  reactive per-step replanner, this closes the loop between a failing
  chain and the adaptive engine: attempt, detect, replan, recover.

- **Adaptive fallback policy (LazyAdaptive)** — with
  `apt_chain ... --adaptive` (which implies `--continue`), every failed
  step is first classified by `modules/failure_verdict` into a verdict
  (lockout, scope, auth, permission, tool_missing, timeout, network)
  with one action: abort, skip, retry or fallback. Fallback-eligible
  failures then consult the curated alternative graph in
  `modules/lazy_fallback`: the next untried Atomic technique whose
  service and credential prerequisites are observable on the target is
  inserted as a `continue_on_error` replan step (the runner's insert cap
  bounds churn; one alternative per attempt ever). A lockout verdict
  never gets an alternative — spraying past a locked account stops the
  spray family outright. `--adaptive --replan` combines both replanners.
  Inspect the policy with `lazy_adaptive` and the graph with
  `lazy_adaptive graph`; the verdict of every failed step shows in the
  rendered result.

## Verb catalog and lazyaddon verbs

The loop only proposes commands the operator enabled. Two surfaces exist:

- `verb sync` refreshes the catalog from the shell scan
  (`cli/command_index.json`); new commands arrive `off`, today's built-ins
  stay `on`.
- Every **enabled lazyaddon** under `lazyaddons/*.yaml` is surfaced as a
  `addon:<name>` verb — off by default, ready to be turned on. Phase maps
  from the addon category; the trigger tokens become keywords.

```text
verb list addon                     # see lazyaddons waiting (keyword search)
verb on addon:adcs_attacks          # enable one (resolved as lazy addon <name>)
verb off addon:adcs_attacks         # revoke
verb sync                           # re-scan after adding new lazyaddons
```

When the loop proposes `auto addon:<name>`, the router translates it to
`lazy addon <name> [target]` and refuses it while the verb is off.
Cost/noise/precondition semantics live in `config/verb_manifests.yaml`
(`modules/verb_manifest.py`) and feed `apt_chain --dry-run` plan checks and
chain/campaign distillation (untyped verbs are reported there).

A verb may declare a `phases:` list in `config/verbs.yaml` (in addition
to the single `phase`) to be advertised to the planner in more than one
kill-chain phase. The chaining verbs (`apt_chain`, `atomic_emulate`,
`atomic_tests`, `atomic_lazyown`) carry the post-foothold set
(`exploit`, `privesc`, `lateral`, `exfil`) so the planner can propose
technique chaining throughout an engagement, matching what the shared
selector cascade already emits.

## Technique chaining and curated recipes

Two shared selectors (`modules/selection`, see its README) widen what the
loop chains:

- `TechniqueChainSelector` compiles two or more phase-ranked (or
  goal-named) MITRE/Atomic techniques into one ordered `apt_chain` of
  `atomic_tests` steps via `modules/chain_synth.synth_technique_chain_data`.
  The `ChainRunner`'s `EdrPacer` then applies the configured jitter and
  sleeper windows between techniques. Synthesis is idempotent — an
  already registered chain is never rewritten.
- `LazyscriptSelector` proposes a curated `lazyscript <name>.ls` recipe
  when its name tokens match the goal or discovered services, so the loop
  runs an operator-authored `.ls` chain instead of rebuilding it verb by
  verb.

Both are on by default and administered like every selector through
`orchestrator.selectors.<name>` (unknown or absent names default to
enabled).

## Harness port (single engine)

The autonomous loop now has one execution path. The planner is the sole intent
generator and emits exploration directions, never commands; the worker claims
one intent and chooses the real tool; the deterministic keyword expansion only
runs when no model backend is available. The port lives in `modules/loop/`:
`harness_prompts`, `tool_registry`, `terminal_reason`, `wrapup`, `goal_agent`,
`planner_agent`, `worker_agent`, `deadline`, `admission`, `cold_graph`,
`findings_flow`, `intercept_rules`, `llm_router` and `modules/traffic/blob_store`.
C2 reads the same state through `lazyc2/blueprints/loop_api.py`
(`/api/loop/tasks`, control, findings, approvals, triggers, evidence).


## Scenario experience, EDR feedback and epochs (`apt_distil`)

`modules/apt_distil/` records every finished campaign as scenario-conditioned
experience: scenario fingerprint (gym, scenario, EDR profile, service stack,
never the container IP), action attempts (success/failure/detection/cost),
Beta-ranked priors and bounded planner/worker prompt blocks. `task_outcome.persist`
feeds the ledger automatically; CTF captures and `winbox eventlogs` feed
capture and EDR detection observations; `edr install` records the active EDR
profile.

- `apt_distil ingest <task>` — distil traffic/intents for one task.
- `apt_distil stats [scenario] [--task T] [--json]` — ranked action priors.
- `apt_distil block --task T` — prompt block for the task scenario.
- `apt_distil scan <format> <path> [--target H] [--task T --apply]` — ingest nmap/httpx/nuclei/bbot.
- `apt_distil edr <task> <profile> <activity> [--detected]` — record an EDR alert/block observation.
- `apt_distil epochs <gym> --n N` / `gym epochs <gym> --n N --target IP` — repeated campaign learning curve
  (wall time, commands, tokens, findings, detection alerts) persisted under `sessions/apt_distil/epochs/`.

Operator surfaces: CLI `lazy_task findings|blindspots` and `lazy_blindspot --scope`
project verification and scoped blind spots; the Loop Console Research tab and
When a loop target belongs to an active gym, `auto_loop` binds `lab=<gym>` automatically and the terminal task is appended as an idempotent epoch in that gym's JSON ledger; no nested `gym epochs` runs are spawned. TUI Research tab show apt_distil summary, recent epoch reports, verification/POE
findings and observation blind spots; the GUI Loops panel polls the same task
intel and launches `gym epochs`; Flask exposes `GET /api/loop/apt-distil`,
`GET /api/loop/task/<id>/apt-distil`, `POST /api/loop/apt-distil/scan`,
`GET /api/loop/gyms` and dry-run `POST /api/loop/gyms/epochs` (live epochs stay
on the CLI). The loop now auto-derives these fields when the model omits them:
worker/planner/deterministic finding reports fill `poe_level` (L3 default) and
verbatim `evidence_quotes` from the proof, and every `record_fact` derives
`observation_scope` (host/path/method from the transcript, negative outcome when
the output shows a failed/denied probe, and standard untested dimensions).

Related ARTEX ports: payload `loop_goal_gate` (or `LAZYOWN_GOAL_GATE=1`) enables
goal ambiguity checks; findings carry `poe_level`/`verification`/`fingerprint`;
the planner sees observation blind spots and planning-progress state in the
task brief.


## Command surface choice (LazyOwn cmd2 vs external shell)

Model worker commands now declare a `surface` in `run_command` (native tool or
JSON text protocol):

- `surface="lazyown"` — one LazyOwn cmd2/auto verb (for example
  `apt_chain apt_ad_windows 192.168.56.10`, `atomic_tests T1001 --non-interactive`).
  Known interactive legacy verbs (`getadusers`, `evilwinrm`, `psexec_py`, ...)
  are refused headless with guidance to use a non-interactive external tool;
  disabled catalog verbs name the catalog instead of looking like a missing binary.
- `surface="shell"` — one external program invocation (`nmap`, `GetADUsers.py`,
  `evil-winrm`, `ldapsearch`). The line is parsed with `shlex` and run with
  `shell=False`; unquoted `; & | < > $() backticks` , control characters,
  redirections and wrapper/interpreter programs (`sh`, `bash`, `python`,
  `env`, `xargs`, `find`, package managers, ...) are refused. Quoted arguments
  (LDAP filters, Windows commands, passwords with spaces) stay intact.

When `surface` is omitted the tool boundary infers a known LazyOwn verb vs an
external binary and still passes the explicit surface to the guarded execution
path; deterministic non-model steps keep the legacy path. Target scope and the
existing `--lhost` operator callback handling remain enforced (operator-side
`--lhost` values are not mistaken for targets), and tool output is always
untrusted data: injected instructions in target output are never executed.

## Code-mode repair loop and cheat sheet

`loop_lazymode_repair_attempts` (default `3`, bounded `0..8`, editable in the
`lazy_orchestrator` Config tab and `payload.json`) sends a failed code-mode
script's real error back to the model for up to N repair rounds. Each repair
prompt includes the failed script and error and asks for a complete corrected
script with a `# FIX:` note. Every resolved or exhausted repair is stored in
`sessions/lazy/codemode_cheatsheet.jsonl` with a human-readable mirror at
`sessions/lazy/codemode_cheatsheet.md`; future code-mode prompts inject the
most relevant unique error signatures and fixes as bounded untrusted hints.


## Swarm mode (flag-gated, default off)

Enable with `orchestrator.swarm.enabled: true` (payload or orchestrator YAML).
The default single planner/worker loop is unchanged while off.

- **Claims/leases**: `modules/loop/swarm.py` stores `swarm_claims` in
  `sessions/db/loop_state.db` (`intent_id` PK, unique `(task_id, family,
  target)`). Families are derived by `lazy_ledger.key_from_command`; claims
  are transactional under `BEGIN IMMEDIATE`, heartbeats extend leases and the
  reaper requeues expired claims. No JSON/file-lock claim store.
- **Roles**: `modules/loop/swarm_roles.py` defines scout (deterministic, no
  LLM), codegen/planner (floor 7B), verifier/mutator (floor 3B). Per-role
  floors are enforced in `task_llm_chain(role=...)` and
  `LlmPool.complete(role=...)`; ordering bids by conformance affinity plus
  `verb_index` BM25 instead of blind round-robin.
- **Event eligibility**: intents with `meta.requires` are eligible only when
  graph facts satisfy every predicate (`swarm.eligible_intents`). A scout fact
  unlocks the dependent exploit claim on the next evaluation and
  `Frontier.pending()` filters by eligibility in swarm mode; only the
  planner writes intents.
- **Slot semaphore**: `LlmPool.slot(member)` bounds concurrent local calls to
  the llama.cpp server slots probed from `/props` or `/slots` (fallback
  member/profile slots). The slot is held only around the model call, never
  while a worker executes tools.
- **Backpressure**: `modules/loop/swarm_backpressure.py` reads the server
  `/slots` snapshot and in-process scheduler stats; growing queues downgrade
  workers to deterministic roles (`_llm_ready` false) and pause new task
  admission. See `docs/swarm-serving.md` for the two-GPU llama.cpp presets
  (`-np 2 -c 16384 --cache-type-k/v q8_0` main, `-np 4 -c 8192` small,
  `CUDA_VISIBLE_DEVICES` per GPU, `--n-cpu-moe` for MoE, never `--tensor-split`).

## Detection risk budget and hardening notes

- `modules/loop/risk_budget.py` treats `limits.detection_budget` as a hard
  per-campaign cap under `mode=enforce` (`blocks_dispatch` pauses planner
  dispatch once exceeded), with phase+sensor weighted accumulation and
  per-phase cooldowns/dwell (`phase_pacing`) consumed by worker and chain
  pacing; `go_quiet` engages as risk accumulates.
- Missing plan effects record a deviation and replan hint (`plan_contract`);
  unmet preconditions queue prerequisite subgoals under enforce.
- The falsifier challenger chooses a member distinct from the planner model
  (`falsifier.challenger_review`), alongside distinct-mechanism retests and
  anti-deception quarantine scoring.
- Manual scan artifacts enter the execution ledger through
  `lazy_scan register <artifact>` / `--trust-manual` (`execution_integrity.
  record_manual_execution`) instead of disabling `LAZYOWN_FACT_PROVENANCE`.


## Handoff policy and local model priority

- `orchestrator.handoff` (YAML profile + lazy_orchestrator Config tab)
  controls foothold-to-beacon handoff: `enabled`, `on_live_beacon`
  (`new_id` default, `reuse` or `skip`) and `rounds`. With `new_id`, the
  automatic loop treats a live beacon on the host as a reason to deploy a
  fresh beacon with a new client id; delivery waits only for that exact
  id, never mistaking the previous beacon's check-ins for the new one.
  In-flight beacon loops are deduplicated by `loop_state`/lease.
- Local `llamacpp` members are always ordered ahead of Groq and other
  backends in `LlmPool.complete`, `members()`, task chains, planner,
  swarm roles and code-mode selection. Model-trust enforcement never
  removes a `llamacpp` member; only the health breaker fails over when
  the local server cannot answer. Codegen still enforces the `<7B` floor
  on known parameter sizes.


## Untrusted credentials and BloodHound collection

- `auto_populate` still refuses to trust an unverified `sessions/credentials.txt`
  for provenance, but now tests each usable pair once against the discovered
  open services (`modules/credential_probe.py`: SSH via `sshpass -e`, SMB via
  owner-only auth file, WinRM via netexec, FTP via curl netrc). Only a pair
  accepted by the target is adopted into `start_user`/`start_pass` and recorded
  as a confirmed world-model credential; rejected pairs never touch payload.
- Raw model-authored `bloodhound-python` commands are repaired by
  `modules/bloodhound_command.py` into the canonical credentialed command
  (`-u/-p/-d/-gc/-ns/-c all --zip` from payload + single credential source),
  fixing empty-password substitutions (`-p $(cat ...)`) and wrong domains.
  The SDK also exposes `lazy.recon.bloodhound(target)` and the code-mode prompt
  directs BloodHound intents there instead of hand-built flags.
