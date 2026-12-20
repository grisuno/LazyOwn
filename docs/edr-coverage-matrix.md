# EDR coverage matrix

Status: v0.5.4. This is a measurement log, not an evasion scoreboard.

The lab answers one narrow question: for a recorded sensor, version, policy
and connectivity configuration, did the sensor block, alert, observe in raw
telemetry, or remain silent while an independent ground truth observed the
behavior? A clean row is valid only for that recorded configuration.

## Schema

Every mutation-oracle decision writes a matrix row from
`modules/beacon_mutation/oracle.py` and `beacon_mutate matrix [run_id]`:

| Field | Meaning |
|---|---|
| `technique` | Tested behavior or mutation recipe |
| `sensor` | EDR/sensor profile from `edrs/` |
| `version` | Sensor or profile version |
| `policy` | Detection/rule policy label |
| `cloud_connectivity` | `local`, `hybrid`, `saas` or `unknown` |
| `state` | `blocked`, `alerted`, `telemetry_only` or `absent` (or `inconclusive`) |
| `verdict` | `clean`, detection state, `inconclusive` or `test_failed` |
| `canary_passed` | Mandatory positive-control evidence |
| `ground_truth_observed` | Independent sensor evidence |

A `clean` verdict requires a passing positive control, live telemetry, a
verified absent delta for that configuration and an observed ground truth
where configured. Missing telemetry fails closed. See
[`docs/beacon-mutation.md`](beacon-mutation.md) and
[`docs/security-posture.md`](security-posture.md).

## Published measurement: WhiteWraith S01 (Linux, default Docker gym)

Source: [`docs/whitewraith-edr-lab.md`](whitewraith-edr-lab.md). Scenario S01
is a local compile-on-victim run (no network exfiltration). Profiles A/B use
CVM interpreter/JIT; C-exec uses `execveat(memfd)`; C-reflect uses a
reflective ELF loader. The evaluated profiles were installed in a privileged
`debian:bookworm-slim` container. These were exploratory lab runs; the
fail-closed mutation oracle and independent ground truth were added
afterwards, so this table is a baseline, not a promoted oracle verdict.

| EDR profile | Version | Policy | Cloud | A | B | C-exec | C-reflect | Block/stop |
|---|---|---|---|---|---|---|---|---|
| `osquery-linux` | 5.24.1 | default | local | missed | missed | missed | missed | no |
| `auditd-linux` | 1.0 | default container | local | missed | missed | missed | missed | no |
| `clamav-linux` | 1.0 | default | local | missed | missed | missed | missed | no |
| `suricata-linux` | 1.0 | ET Open | local | missed | missed | missed | missed | no |
| `wazuh-linux` | 1.0 | default (no manager) | local | missed | missed | missed | missed | no |
| `crowdsec-linux` | 1.0 | default | local | missed | missed | missed | missed | IP ban only |

Limits of that baseline: osquery event publishers were disabled in the
container, auditd had no host rules and `auditctl` returned `Operation not
permitted`, S01 generated no network traffic, and Wazuh had no manager
connection. Those are laboratory telemetry gaps, not proof that the products
cannot detect the behavior. The new `auditd-linux` profile ships the concrete
`execve,execveat`, `memfd_create` and `init_module,finit_module` rules and
the oracle now rejects silent telemetry instead of calling it a clean miss.

## Published measurement: Windows mutation oracle

No Windows EDR row is promoted until it has a passing positive control,
verified pipeline health, dwell-aware collection and independent ground truth.
The catalogue in `edrs/` (31 profiles: 17 Windows, 14 Linux) is implementation
coverage; every profile declares telemetry, health, canary and matrix fields.
Use `beacon_mutate matrix [run_id]` on a completed run to publish rows.

## How to add a row

1. Install the profile on a running gym machine with `edr start <profile> <machine>`.
2. Verify pipeline liveness with the profile `telemetry_health_cmd`.
3. Run `beacon_mutate run ... --edr <profile>` (Windows oracle) or the
   documented Linux harness.
4. Export only completed rows with `beacon_mutate matrix [run_id]`.
5. Keep the row tied to the exact sensor version, policy label, cloud
   connectivity and ground-truth source. Do not generalize a row to another
   configuration.
