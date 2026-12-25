# Beacon mutation subsystem

Mutation recipes and lab evaluation for the Windows `beacon` lazyaddon and the
Linux `blacksandbeacon` BlackWraith v4 variant.

Responsibilities: `oracle.py` orchestrates lab gates, `detection.py` parses
alerts/telemetry and computes the baseline delta, `surfaces.py` maps every
recipe knob to the detection surface it can change, `matrix.py` owns the row
schema, promotion gate, summary and Markdown rendering, `longevity.py` owns
lineage fields, series clusters and the lineage boundary, `priors.py` folds
stored rows into Beta priors for the LLM mutation planner, `service.py` runs
candidates and fallback delivery, and `sandbox_linux.py` builds the Linux
compile-on-victim candidate with recorded toolchain metadata.

The subsystem never edits `external/.exploit/beacon`,
`external/.exploit/blacksandbeacon`, `lazyaddons/beacon.yaml`,
`lazyaddons/blacksandbeacon.yaml` or `payload.json`. It copies the target
source tree into a temporary sandbox under `sessions/beacon_mutations/work/`,
applies a YAML recipe (parameter overrides, build environment and unified
source patches), compiles, and tests the candidate against the configured
WinBox or Linux Docker EDR lab.

Recipes are stored in:

- `config/beacon_mutations/*.yaml` — versioned seed recipes.
- `sessions/beacon_mutations/profiles/*.yaml` — promoted winning recipes.
- `sessions/beacon_mutations/reports/*.jsonl` — evaluation audit logs.

## Recipe contract

```yaml
schema: lazyown.beacon-mutation/v1
id: my_recipe
randomize: true
params:
  anti_analysis:
    skip_debugger: 1
    allow_vm_build: true
  min_jitter_pct: 20
  max_jitter_pct: 55
env:
  AA_SKIP_BIOS: "1"
patches:
  - path: gen_beacon.sh
    sha256: <sha256 of the unpatched sandbox file>
    diff: |
      --- a/gen_beacon.sh
      +++ b/gen_beacon.sh
      @@ -1,1 +1,1 @@
      -old
      +new
```

With `randomize: true` each candidate derives a fresh seed, compiled nonce
injected into `beacon.c`/`stub.c` or the Linux v4 source, sleep/jitter and
client suffix from that seed. The seed is stored in the report so a winning
binary hash can be reproduced. Randomization changes build hashes without
touching the repository source.

Linux recipes set `target: blacksandbeacon` and may use `binary_name`,
`sleep_base_ms`, `min_jitter_pct`, `max_jitter_pct`, `user_agent`,
`user_agent_1..3`, `masq`, `compile_on_victim`, `self_delete`, `anti_debug`,
`wipe_env`, `seal_state` and `client_id_suffix`. The sandbox writes the
C2-aligned `config.json`, injects the build nonce and builds the v4
BlackWraith target with the external miniGCC/ld/cvm toolchain selected by
`TOOLS` (payload `bsb_tools_path` / `tools_path` overrides it).

The last-resort Windows handoff stage is armed with
`loop_windows_mutation_fallback: true` in `payload.json` and runs only after
`agent_beacon`, `compressloader`, `CVE-2022-22077` and `beacon.exe` fail to
produce a check-in.

## Measurement instrumentation

Every allowlisted knob declares its detection surfaces in `surfaces.py`
(`artifact_static`, `process_behavior`, `memory`, `network`). When the EDR
profile declares `matrix.detection_surface`, the mutation planner rejects
LLM proposals whose declared knobs cannot change that surface; the seed
baseline still runs. Candidate report rows carry `change_surfaces`.

LLM proposals are validated before build and retried with the previous
validation error (bounded by `MutationEngine(llm_retries=...)`) so malformed
YAML does not silently end a candidate budget. Linux candidates record
`build_metadata` in reports: make/compiler identity, source and toolchain git
revisions and effective build flags.


## Lab reachability and detection

When the C2 bind interface is on a different subnet than the target's route
to the host (WinBox on libvirt while the C2 listens on the AD-lab vboxnet),
the engine starts a transparent TCP relay on the reachable host interface for
the C2/HTTP ports and builds candidates against that address. The C2 itself is
not restarted and the gym keeps running.

## Oracle evidence contract

Every candidate must pass the same fail-closed gates:

1. Static prefilter accepts the built artifact.
2. The configured Windows or Linux Docker gym machine and EDR target resolve
   and verify, including telemetry pipeline liveness (`telemetry_health_cmd`
   patterns, not only a `RUNNING` service).
3. The mandatory positive control (built-in EICAR + child-process canary or
   the profile `canary_cmd`) is observed by the EDR. A silent canary is
   `inconclusive`, never `clean`.
4. The candidate delta is classified as `blocked`, `alerted`,
   `telemetry_only` or `absent`. Missing, empty, unavailable or
   permission-denied telemetry fails closed.
5. Ground truth (`ground_truth_cmd` or payload
   `loop_windows_mutation_ground_truth_cmd`) observes the execution when
   configured. A silent ground truth sensor is `test_failed`, not a clean
   miss.
6. The beacon checks in and the post-foothold `beacon_loop` records the
   expected Windows escalation sequence. The oracle disables the optional
   Mr Hyde campaign-hider install during this gate so the rootkit cannot hide
   or contaminate later candidates in the same measurement run.

The oracle waits a configurable dwell window before the post-run verdict
(`loop_windows_mutation_dwell_sec`, default 20 seconds). WinBox
snapshot/restore is per candidate by default; set
`loop_windows_mutation_snapshot: false` to opt out. When no snapshot
transport exists, the oracle logs the limitation and uses the same
baseline/current delta and evidence gates.

Each decision includes a `matrix` row with technique, sensor, platform,
version, policy, cloud connectivity, runtime, `measured_at`,
`measurement_class`, `oracle_scope`, state, verdict, telemetry, canary and
ground-truth evidence plus provenance (`run_id`, `candidate_id`,
`attempt_index`, `recipe_id`). `beacon_mutate matrix [run_id] [--summary]
[--markdown] [--published]` reads stored reports and prints rows, a
per-configuration attempts/time-to-evasion summary, a Markdown table or only
promotable rows. Legacy rows without the schema default to `catalogue` and
are never promotable. Defender/EDR queries run through `-EncodedCommand` so
PowerShell pipelines keep their quoting under WinBox guest-agent execution.

Mutation does not change technique-invariant detections (process-chain or
memory rules), the oracle exists only in the lab (`oracle_scope=lab_only`),
and telemetry is recorded even when no alert fires (`telemetry_recorded`).
Profiles may declare `matrix.detection_surface`; otherwise it is `unknown`.

The full operator guide, oracle contract, EDR catalogue fields, Blister
sequence and WhiteWraith/EDR lab findings live in
[`docs/beacon-mutation.md`](../../docs/beacon-mutation.md),
[`edrs/README.md`](../../edrs/README.md) and
[`docs/whitewraith-edr-lab.md`](../../docs/whitewraith-edr-lab.md).
