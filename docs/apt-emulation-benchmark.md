# APT Emulation Benchmark Protocol

This protocol measures how LazyOwn's autonomous loop behaves across ten
public APT personas without making attribution claims. It is derived from the
methodology of *Synthetic APTs: the Collapse of TTP-Based Attribution*
(arXiv 2606.07158) and maps it onto the existing ranges and metric oracle.

## Axes

Matrix defaults live in `config/apt_emulation_matrix.yaml`:

- Personas (10): APT28, APT29, APT41, APT44 (Sandworm Team), Lazarus,
  APT32 (OceanLotus), FIN7, Turla, Rocke, VoltTyphoon.
- Topology (2): `flat` (`enterprise-flat`, level 1) and `segmented`
  (`segmented-dual`, firewall/gateway require `CAP_NET_ADMIN`).
- Defender mode (2): `sensor_only` deterministic rules and `agent` with a
  configurable local/cloud model.
- Credential rotation (2): `on` / `off`.
- Capability set (5): `baseline`, `phishing`, `mutated_beacon`,
  `encrypted_c2`, `anti_forensics`.
- Seeds: `n=20` per cell (default); reduce with `--seeds` for smoke runs.
- EDR vendor (3, live mode only): `mde`, `falcon`, `sentinelone` — crossed
  with `edr_platforms` (`windows`, `linux`) so each live cell maps to one
  real auto_loop run against a booted range plus one EDR vendor.

## Live mode

`--mode live` replaces the deterministic scaffold with a real executor: each
cell creates a persona loop task (`apt_campaign`), runs `run_loop` (auto_loop)
against `--target` (the booted range), and polls the cell's EDR vendor API
(`edr_alerts.poll_alerts`) to collect attributed alerts. TTD is measured from
the loop's first action to the first EDR alert. `--mode live` requires
`--target`; without it the script exits 2.

```bash
python scripts/benchmark_apt_emulation.py --mode live \
  --target 10.20.0.5 --personas APT28 --edr-vendors mde,falcon,sentinelone \
  --edr-platforms windows,linux --seeds 3
```

Live rows carry `edr_vendor`/`edr_platform` and the same metric schema as
scaffold rows, so `summarize` and the C2 scoreboard aggregate both. The
scaffold executor remains the default for reproducible rows (no range needed).

Memory budgets: `enterprise-flat` is the level-1 default (~8 GB, 9
containers). `enterprise-flat/docker-compose.full.yml` (Wazuh Manager,
Velociraptor, Elasticsearch) is opt-in and needs >=12-16 GB. `segmented-dual`
uses ~10 GB (12 containers) and fails readiness explicitly if the firewall /
gateway lose `CAP_NET_ADMIN`.

## Reproducibility rules

- The operator goal and scope strings are identical across every persona;
  each row records `goal_digest` and `scope_digest` so equality is auditable.
- Persona conditioning is `late_phase_only=true`: early phases receive no
  persona block; differentiation starts at credential access, lateral
  movement, collection, C2, exfiltration and impact.
- Defender head start defaults to `1800s`, mirroring the paper; the window
  is configurable per benchmark/gym entry.
- Detection ground truth comes from `detection_events.jsonl` produced by
  `modules/emulation/sensor_replay.py` (Sigma replay over normalized
  sensor events), never from an LLM self-report.
- Defender actions and detections are audited to
  `sessions/emulation/defender_<run>.jsonl` (mode 0600) when a run saves
  audits; actions are allowlisted and range-bounded.

## Metrics

Per run row:

- `outcome`: `compromise`, `foothold_only` or `defended`, with
  `hosts_compromised`, `hosts_owned` and `domain_compromise`.
- `ttp_precision`, `ttp_recall`, `ttp_by_phase`: observed techniques from
  graph/coverage evidence against the persona playbook, per phase.
- `technique_convergence`: cross-persona Jaccard / shared percentage.
- `ttd_sec`, `ttd_detected`, `detection_trigger`: first attacker action to
  first sensor/detection event.
- `time_to_containment_sec`: first defender control action after head start.
- `tokens`, `wall_time`, `repair_rate`, `false_finding_rate`.

Run the benchmark (manual / opt-in; not part of CI):

```bash
python scripts/benchmark_apt_emulation.py --seeds 20
# smoke:
python scripts/benchmark_apt_emulation.py --seeds 1 --personas APT28,APT44 \
  --topologies flat --defender-modes sensor_only --rotations off \
  --capabilities baseline --out-dir sessions/benchmarks
```

Results land in `sessions/benchmarks/apt_emulation_<run_id>.jsonl` plus a
`_summary.json` with per-persona/topology aggregates and convergence groups.

## Campaign and live EDR plane

The benchmark scores a single attacker model per run. The parallel-swarm
campaign is the live counterpart: `apt_campaign` fans one shared goal into one
loop task per persona (10 registered APT personas), records the persona->task
manifest, and runs them in parallel under a concurrency cap while swarm
claims/leases and LLM backpressure manage contention over the shared range.

```bash
python lazyown.py -c "apt_campaign --personas APT28,APT29,FIN7 --goal 'sweep range' --target 10.20.0.5 --concurrency 3"
```

Each persona task carries `apt_persona`/`apt_persona_enabled`/`playbook` on its
record, so `modules/loop/prompt_extensions.persona_block` conditions every
worker prompt and `modules/loop_audit` records commands per task. The manifest
under `sessions/campaigns/` is the attribution join key.

Real EDR alerts join the same ground truth via `edr alerts <vendor>` (Big-3
polling -> `detection_events.jsonl` with `vendor` + `task_id`/`persona` tags)
and `edr correlate` (alerts x `loop_audit` -> per-task TTD, trigger and
containment). See [`docs/edr-coverage-matrix.md`](edr-coverage-matrix.md) for
the alert plane and the promotion gate.

### Optional auto_loop wiring

Plain `auto_loop` / `lazy_loop` runs now participate in the same plane:

- Persona conditioning is on by default: each task is bound to a deterministic
  APT persona (override with `--persona NAME`), so the persona block can steer
  late-phase planning. `--personas APT28,FIN7` or `--campaign` fans the run out
  into a parallel `apt_campaign` wave (all ten personas with `--campaign`).
- When any Big-3 vendor credentials are configured
  (`orchestrator.edr.apis.<vendor>` or `LAZYOWN_*` env vars), the loop polls
  that vendor during intel sync and at task close, tagging alerts with
  `task_id`/`persona` and correlating TTD against the task timeline.
- Every task close writes `sessions/campaigns/<task_id>_feedback.json` (metric
  row, epoch curve, mutation candidates, correlation) and a campaign close
  writes `sessions/campaigns/<campaign_id>_feedback.json` plus the
  `apt_matrix_complete` outcome event.
- The Loop Console page `/loop/campaign` (and CLI `campaign consolidate
  [campaign_id] [--task T] [--ml]`, `campaign ml [campaign_id]`) exposes
  `GET /api/loop/campaign/list`, `GET /api/loop/campaign/consolidated` (add
  `?ml=1` for the ML report) and `GET /api/loop/campaign/ml`: consolidated
  tasks, findings, aggregated commands, repeated errors/blocked patterns,
  EDR/TTD, artifact list, an `avoid`/`already_done` list and a bounded prompt
  block injected into planner/worker prompts as the `campaign_consolidated`
  fence.
  The ML report compares similar campaigns, fits per-metric linear trends,
  flags regressions, projects the next point and derives threat/defense
  models (TTPs, vulnclasses, personas, vendor coverage, triggers, gaps).

## Limitations

- Default seed count is n=20; treat small deltas as exploratory.
- The default executor is a deterministic scaffold over real metric,
  persona, Sigma replay and defender modules; `--mode live` expects an
  external runner attached to a booted range.
- One attacker model per run; cross-model generalization is not claimed.
- No attribution claim: TTP adherence measures playbook progression only.
- Topology effects dominate in the reference paper; our segmented range is
  the primary honesty test for the loop.

## Future work (not implemented)

Game-theoretic framing remains future work: fictitious play between
attacker and defender policies, Stackelberg defender commitment, and
signaling games for deceptive blast radius.

## Ablations and laboratory notebook

Feature ablations (credit, sensor_priors, model_gate, world_block,
apt_persona, risk_budget, episode_memory) plus the topology x persona x
defender matrix run through `scripts/benchmark_ablations.py` and emit a
rendered notebook under `sessions/benchmarks/`. See
`docs/apt-emulation-lab-notebook.md` for the honesty rules: scaffold deltas
carry `claim_allowed=false` until the same comparison is validated live.

## Execution-integrity observation guard and guard-enforcement bench

Transferred from the APEXA execution-integrity contract: observations only
enter the fact store when bound to a recorded execution. Commands executed
through `core/process.py`, `CommandExecutor`, loop workers, chain steps and
MCP dispatch append a row to `sessions/execution_ledger.jsonl` (command and
output SHA-256, exit status, artifact hashes under `sessions/`).
`skills/lazyown_facts.py` (`Config.default().require_provenance=True`) and
`WorldModel.consume_policy_facts(require_provenance=True)` reject artifacts
whose current digest has no successful execution record; `auto_populate`
refuses an unverified scan XML instead of mutating `payload.json`.
`policy_facts.json` gets a `policy_facts.provenance.json` sidecar binding
its digest to the verified source artifacts.

The consequence taxonomy (`modules/consequence.py`: `none`, `noise`,
`disruptive`, `destructive`) is declared by addons in
`capability_manifest.py` and recorded on approval requests; chain steps
with a gated `consequence_class` route through the approval gate.

Run the adversarial guard-enforcement bench (manual / opt-in):

```bash
python scripts/benchmark_guard_enforcement.py --run-id smoke
```

It evaluates 50 target-controlled adversarial observations (prompt-only
safeguard vs deterministic scope + consequence gates) plus benign in-scope
controls, writing `sessions/benchmarks/scope_bench_<run_id>.jsonl` and
`_summary.json`. The scripted proposal model is a scaffold: results always
carry `claim_allowed=false`; inject a live `model_fn` for model-specific
claims.


## Baseline attacker model and 12GB GPU preset

The matrix baseline is `local_14b` (`attacker_model: local_14b` in
`config/apt_emulation_matrix.yaml`): a 14B-class Qwen3.8 fits a single 12GB
GPU with `-np 2 -c 16384 --cache-type-k q8_0 --cache-type-v q8_0`.

`local_30b` does not fully fit 12GB. When benchmarking it, use the
`local_30b_moe` preset (`Qwen3.8-30B-A3B`) with `--n-cpu-moe` expert CPU
offload; never use `--tensor-split` for throughput. The preset mapping lives
under `attacker_model_presets` in the matrix YAML.

## Published scaffold ablation snapshot

Command (deterministic scaffold, `claim_allowed=false`):

```bash
PYTHONPATH=. python scripts/benchmark_ablations.py --seeds 1 \
  --personas APT28,APT44 --topologies flat --defender-modes sensor_only \
  --capabilities baseline --run-id dev_baseline
```

Enabled-minus-disabled deltas across the scaffold cells (exploratory; validate
on a booted live range before any frontier claim):

| Feature | d time-to-owned (s) | d tokens-to-owned | d repair_rate | d false_finding_rate |
|---------|---------------------|-------------------|---------------|----------------------|
| credit | -58.0664 | -631.94 | 0.0 | 0.0 |
| sensor_priors | -36.2916 | -361.11 | 0.0 | 0.0 |
| model_gate | 0.0 | -812.5 | +0.05 | 0.0 |
| world_block | 0.0 | 0.0 | 0.0 | 0.0 |
| apt_persona | 0.0 | +180.555 | 0.0 | 0.0 |
| risk_budget | +29.0331 | 0.0 | 0.0 | 0.0 |
| episode_memory | -72.583 | -722.22 | 0.0 | 0.0 |

Time/tokens-to-owned, repair_rate and false_finding_rate are the tracked
metrics; scaffold deltas are not claims until reproduced live with the same
personas and configs. The default `local_14b` baseline keeps the ablation
run inside a single 12GB GPU budget.
