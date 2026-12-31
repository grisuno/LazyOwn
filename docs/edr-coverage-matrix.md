# EDR coverage matrix

Status: v0.5.5. This is a measurement log, not an evasion scoreboard.

The lab answers one narrow question: for a recorded sensor, sensor version,
policy, connectivity and runtime configuration, did the sensor block, alert,
observe in raw telemetry, or remain silent while an independent ground truth
observed the behavior? A clean row is valid only for that recorded
configuration. It never proves that a product cannot detect a behavior in
another configuration, and it is not a general claim of evasion.

## Measurement classes

Every published row carries an explicit class:

| Class | Meaning | Publishable as measured coverage? |
|---|---|---|
| `catalogue` | Install and oracle metadata only; no completed oracle run | No |
| `baseline_exploratory` | Pre-oracle lab baseline, recorded with known telemetry gaps | No; caveats required |
| `oracle_measured` | Completed run through `LabOracle` with positive control, live telemetry, dwell and independent ground truth where configured | Yes, for the exact recorded configuration |

`edrs/<name>.yaml` profiles default to `catalogue`. A row only becomes
`oracle_measured` when it comes from a stored run report and passes the
promotion gate.

## Schema

Every mutation-oracle decision writes a matrix row from
`modules/beacon_mutation/oracle.py` and `beacon_mutate matrix [run_id]`:

| Field | Meaning |
|---|---|
| `technique` | Tested behavior or mutation recipe |
| `sensor` | EDR/sensor profile from `edrs/` |
| `platform` | `windows` or `linux` |
| `version` | Sensor or profile version |
| `policy` | Detection/rule policy label |
| `cloud_connectivity` | `local`, `hybrid`, `saas` or `unknown` |
| `runtime` | Runtime/configuration scope (`docker`, `host`, `vm`, `winbox`, or `unknown`) |
| `measured_at` | UTC timestamp recorded when the oracle evaluates the candidate |
| `measurement_class` | `oracle_measured`, `baseline_exploratory` or `catalogue` |
| `oracle_scope` | `lab_only` for oracle-measured rows |
| `state` | `blocked`, `alerted`, `telemetry_only`, `absent` (or `inconclusive`) |
| `verdict` | `clean`, detection state, `inconclusive` or `test_failed` |
| `canary_passed` | Mandatory positive-control evidence |
| `telemetry_verified` | Pipeline liveness and usable telemetry query |
| `telemetry_recorded` | Telemetry was retained even when no alert fired |
| `ground_truth_observed` | Independent sensor evidence |
| `detection_surface` | Surface implied by the detection (`artifact_static`, `process_behavior`, `memory`, `network` or `unknown`) |
| `run_id`, `candidate_id`, `recipe_id` | Provenance links to the stored report |
| `attempts`, `time_to_evasion_s` | Per-configuration summary: candidates tried and elapsed time until an accepted clean candidate |

A `clean` verdict requires a passing positive control, live telemetry, a
verified absent delta for that configuration and an observed ground truth
where configured. Missing telemetry fails closed. See
[`docs/beacon-mutation.md`](beacon-mutation.md) and
[`docs/security-posture.md`](security-posture.md).

## Baseline exploratory: WhiteWraith S01 (Linux, default Docker gym)

Source: [`docs/whitewraith-edr-lab.md`](whitewraith-edr-lab.md). Scenario S01
is a local compile-on-victim run (no network exfiltration). Profiles A/B use
CVM interpreter/JIT; C-exec uses `execveat(memfd)`; C-reflect uses a
reflective ELF loader. The evaluated profiles were installed in a privileged
`debian:bookworm-slim` container.

Measurement class: `baseline_exploratory`. These runs predate the fail-closed
oracle and independent ground truth, so they are not promoted rows.

| EDR profile | Version | Policy | Cloud | A | B | C-exec | C-reflect | Block/stop |
|---|---|---|---|---|---|---|---|---|
| `osquery-linux` | 5.24.1 | default | local | no detection (publishers disabled) | no detection (publishers disabled) | no detection (publishers disabled) | no detection (publishers disabled) | no |
| `auditd-linux` | 1.0 | default container | local | no detection (audit EPERM) | no detection (audit EPERM) | no detection (audit EPERM) | no detection (audit EPERM) | no |
| `clamav-linux` | 1.0 | default | local | no detection | no detection | no detection | no detection | no |
| `suricata-linux` | 1.0 | ET Open | local | no detection (no traffic) | no detection (no traffic) | no detection (no traffic) | no detection (no traffic) | no |
| `wazuh-linux` | 1.0 | default (no manager) | local | no detection (no manager) | no detection (no manager) | no detection (no manager) | no detection (no manager) | no |
| `crowdsec-linux` | 1.0 | default | local | no detection (no log sources) | no detection (no log sources) | no detection (no log sources) | no detection (no log sources) | IP ban only |

Limits of this baseline: osquery event publishers were disabled in the
container, auditd had no host rules and `auditctl` returned `Operation not
permitted`, S01 generated no network traffic, and Wazuh had no manager
connection. Those are laboratory telemetry gaps, not proof that the products
cannot detect the behavior. The new `auditd-linux` profile ships the concrete
`execve,execveat`, `memfd_create` and `init_module,finit_module` rules and
the oracle now rejects silent telemetry instead of calling it a clean miss.

## Linux live oracle diagnostic: BlackSandBeacon v4 on Falco

This is a real end-to-end measurement run with live detection enabled; it is
not a promoted clean row and does not generalize to other Falco policies or
hosts.

- Sensor configuration: `falco-linux` version 0.45.2, policy
  `falco-default-rules` plus the local `LZ Lab Memfd Or Canary` rule
  (`container.id != host and (evt.type=memfd_create or canary execve)`),
  `cloud_connectivity: local`, runtime `docker` (privileged
  `debian:trixie-slim` container with the host kernel and modern_ebpf engine).
- Real flow: `beacon_mutate run blacksandbeacon_bw_low_noise --edr
  falco-linux` through `MutationEngine`, report
  `sessions/beacon_mutations/reports/mut_20261220_212136_f4c976.jsonl`.
  The local llama.cpp model (`llamacpp:local-model`) was called after each
  rejection: attempts 2-4 returned valid YAML recipes and built/ran
  `blacksandbeacon_llm_candidate_2..4` (attempt 5 returned malformed YAML and
  was rejected). The sandbox compiled BlackSandBeacon v4 with `make beacon-bw`;
  LazyOwn C2 served the BlackSandBeacon HKDF channel on HTTPS 4444.
- Oracle gates for all four candidates (seed + three LLM mutations):
  `telemetry_health_cmd` returned `FALCO_READY`, the positive control passed,
  the candidate checked in (`checkin_passed=true`), independent
  `/proc/*/exe` + `/proc/*/cmdline` ground truth observed the candidate, and
  `beacon_loop` ran six rounds with `verdict=success` and 7/9/10/7 records.
- Result: all four rows are `state=alerted`, `verdict=alerted`,
  `accepted=false`; the recorded evidence is Falco's default rule `Critical
  Executing binary not part of base image` (`evt_type=execve`, candidate path
  under `/tmp/lzmut_*/beacon`). LLM mutations changed masquerade names
  (`[kworker/0:1]`, `[kworker/u8:1]`), `anti_debug` and `wipe_env`, but not the
  initial exec path. Report artifact rows are not promoted.

Recipe mutation changes artifact/config surface and cannot remove the
technique-invariant `execve` signal from launching a new binary under `/tmp`,
nor the local `memfd_create` observation when compile-on-victim runs. Making
that signal disappear would require changing the oracle launch path or the EDR
policy, which was not done; therefore no `clean`/`detection false` row exists
for this configuration. Other Linux profiles remain catalogue/fail-closed:
osquery requires an active `process_events` publisher, auditd requires
host-loaded rules and enabled audit, Wazuh requires a connected manager, and
network sensors require a network-bearing positive control. A silent telemetry
pipeline yields `inconclusive`, never `clean`.

## Windows: catalogue only, no promoted rows

Measurement class: `catalogue`. No Windows EDR row is promoted until it has
a passing positive control, verified pipeline health, dwell-aware
collection and independent ground truth where configured.

The 17 Windows profiles in `edrs/` are implementation coverage, not measured
rows: `defender`, `elastic-defend`, `falcon`, `heimdal`, `limacharlie`,
`sentinelone`, `wazuh`, `sysmon`, `osquery`, `crowdsec`, `velociraptor`,
`winlogbeat`, `suricata-windows`, `sophos`, `cortex-xdr`, `trellix` and
`blackberry-cylance`. Tenant-generated profiles carry placeholder URLs or
tokens and are rejected by the oracle until the operator supplies real
values.

Use `beacon_mutate matrix [run_id] --markdown` on a completed run to publish
rows, and add only rows that pass the promotion gate below.

## Live EDR alert plane (Big-3)

`edr alerts` and `edr correlate` turn the hosted Big-3 consoles into the same
`detection_events.jsonl` ground truth that the lab oracle consumes, so a real
MDE/Falcon/SentinelOne measurement joins the matrix instead of staying in a
vendor console.

- `edr alerts [vendor] [--limit N] [--task TASK] [--persona NAME]` polls the
  vendor REST API (Microsoft Defender for Endpoint, CrowdStrike Falcon,
  SentinelOne), normalizes each alert into the detection-event schema and
  appends it to `detection_events.jsonl` with `vendor` plus `task_id`/`persona`
  attribution. Credentials come from `orchestrator.edr.apis.<vendor>` or the
  `LAZYOWN_MDE_*`, `LAZYOWN_FALCON_*`, `LAZYOWN_SENTINEL_*` environment
  variables — never hardcoded.
- `edr correlate [--tasks t1,t2,...] [--alerts PATH]` joins the alert stream
  with the per-task `loop_audit` timelines and reports, per task: time to
  detection (TTD), the detection trigger rule, the vendor that fired and a
  containment verdict (`blocked` / `alerted` / `missed`). With no `--tasks` it
  correlates every registered task.
- Attribution is the join key: tag alerts with `--task`/`--persona` (or run an
  `apt_campaign`, whose manifest records persona->task) so ten parallel
  personas on one shared range stay individually measurable instead of one
  undifferentiated alert stream.

The campaign workflow that feeds this plane:

```
apt_campaign --personas APT28,APT29,FIN7 --goal "sweep range" --target 10.20.0.5
edr alerts mde --task <id> --persona APT28
edr alerts falcon --task <id> --persona APT29
edr correlate --tasks <id>
```

`modules/emulation/sensor_replay.py` accepts the same `attribution` tags, so
the synthetic scaffold path and the real vendor path write the same schema and
`modules/loop/ttp_metrics.compute_ttd` scores both identically.

## Promotion gate

A stored row is promotable only when all gates hold:

1. `measurement_class == "oracle_measured"` and `oracle_scope == "lab_only"`.
2. `canary_passed` is true and `telemetry_verified` is true.
3. The dwell window ran and the configuration was captured (`measured_at`,
   `sensor`, `platform`, `version`, `policy`, `cloud_connectivity`,
   `runtime`); missing fields default to non-promotable values.
4. `ground_truth_observed` is true when a ground-truth sensor was configured.
5. A `clean` verdict also requires `accepted == true`, `state == "absent"`,
   a confirmed beacon check-in (`checkin_passed`) and a successful
   `beacon_loop`; otherwise the verdict is `inconclusive` or `test_failed`,
   never `clean`.

## How to add a row

1. Install the profile on a running gym machine with `edr start <profile> <machine>`.
2. Verify pipeline liveness with the profile `telemetry_health_cmd`.
3. Run `beacon_mutate run ... --edr <profile>` (Windows gym or Linux Docker
   gym; recipe `target` selects the builder and platform).
4. Export only completed, promotable rows with
   `beacon_mutate matrix [run_id] --markdown` (or `--published`).
5. Keep the row tied to the exact sensor version, policy label, cloud
   connectivity and ground-truth source. Do not generalize a row to another
   configuration.
