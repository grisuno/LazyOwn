# edrs/ — EDR catalogue for stealth testing

One YAML per free-tier / trial EDR or endpoint sensor that can be installed on
a discovered gym machine (WinBox, AD training lab, or a Linux Docker gym
container) to measure the stealth layer of `auto_loop`, `auto_pwn`, the beacon
chains and `beacon_mutate`.

## Contract

- File name = catalogue key (`edrs/wazuh.yaml` → `edr start wazuh`,
  `edrs/osquery-linux.yaml` → `edr start osquery-linux`).
- Discovered by `modules/edr_catalog.load_catalog()` — zero code changes
  to add an EDR: drop `edrs/<name>.yaml`, run `edr list`.
- Required fields: `name`, `agent_url`, `agent_installer`, `install_cmd`,
  `service`, `verify_cmd`, `uninstall_cmd`. Optional: `platform` (default
  `windows`, also `linux`), `manager` (Docker image/ports for the operator
  host), `processes`, `notes`, `free_tier`.
- Oracle measurement fields: `version`, `policy`, `cloud_connectivity`,
  `detect_cmd`, `detect_patterns`, `block_patterns`, `telemetry_cmd`,
  `telemetry_patterns`, `telemetry_health_cmd`, `telemetry_health_patterns`,
  `canary_cmd`, `canary_patterns`, `canary_mode` (`detect` or `telemetry`),
  `canary_cleanup_cmd`, `ground_truth_cmd`, `ground_truth_patterns`, `rules`,
  optional `matrix` metadata and `measurement_class`. Profiles default to
  `measurement_class: catalogue`; only `oracle_measured` rows are publishable
  as measured coverage. These are parsed by `EdrProfile` without code changes.
- Tenant placeholders (`<paste-...>`, `your-tenant`, `your-trial-console`)
  mark a profile as not installable until edited; the oracle refuses them
  fail-closed (`EdrProfile.has_unresolved_placeholders`).
- `install_cmd` supports the `{manager_host}` placeholder (substituted with
  the orchestrator `edr.manager_host` or `--host`). Installers that do not use
  the placeholder do not require a manager host.
- `agent_url: builtin://<name>` marks a package-manager-only Linux profile
  (for example `builtin://auditd`): the shell skips the host download and
  upload, and `install_cmd` runs inside the selected Docker gym.
- `rules` documents the exact audit/IDS/detection rules expected by the
  profile; `auditd-linux` ships the concrete `execve,execveat`,
  `memfd_create` and `init_module,finit_module` audit rules.

## Commands

```
edr list                             # catalogue table
edr machines                         # discovered Windows + Docker gym machines
edr manager <name>                   # deploy the manager container (operator host)
edr start <name> [machine]           # install on active/single gym or named machine
edr install <name> [machine] [--host IP]
edr status [name] [machine]          # verify service (default: active EDR)
edr stop <name> [machine]            # silent uninstall/stop on the machine
edr uninstall <name> [machine]
```

Machine selection filters by the profile platform. Omitted targets the active
gym machine (or the single running one); pass `--machine ws1`,
`--machine winbox`, `--machine metasploitable`, `--machine php2shell56`, a
container name, scenario slug, or IP to choose explicitly. The gym keeps
running; only the selected machine receives the installer. Windows guests use
WinBox virtio-fs or WinRM/SMB; Linux Docker gyms use `docker exec`/`docker cp`.

## Platform notes

- **Windows**: WinBox and AD training lab hosts; installers are MSI/EXE via
  WinBox or WinRM.
- **Linux Docker gyms**: containers started by `lab start <scenario>` or
  `gym start` (`lazyown-lab-*`), plus the manual `php2shell-target` compose.
  Profiles declare `platform: linux` and Linux `verify_cmd`/`install_cmd`.
  Containers are ordinary Linux userspaces (usually no systemd); profiles that
  need kernel audit/eBPF capabilities call that out in `notes`.
- Windows profiles: `defender`, `elastic-defend`, `falcon`, `heimdal`,
  `limacharlie`, `sentinelone`, `wazuh`, `sysmon`, `osquery`, `crowdsec`,
  `velociraptor`, `winlogbeat`, `suricata-windows`, `sophos`, `cortex-xdr`,
  `trellix`, `blackberry-cylance`.
- Linux profiles: `auditd-linux`, `clamav-linux`, `crowdsec-linux`,
  `osquery-linux`, `suricata-linux`, `wazuh-linux`, `falco-linux`,
  `tetragon-linux`, `tracee-linux`, `aide-linux`, `rkhunter-linux`,
  `snort-linux`, `zeek-linux`, `auditbeat-linux`.
- Paid/trial profiles use tenant-generated URLs and tokens; edit the
  placeholder `agent_url` and `install_cmd` before installing. Free/open-source
  profiles use direct release URLs or `builtin://` package installs.

## Oracle measurement contract

`modules/beacon_mutation/oracle.py` consumes the profile fields above:

- A mandatory positive control runs before every candidate. The built-in
  canary writes the harmless EICAR test string and starts a child process;
  `canary_cmd`/`canary_patterns` can replace it. A silent canary yields
  `inconclusive`, not `clean`.
- `telemetry_health_cmd` must prove the pipeline is live (rules loaded,
  publishers enabled, probes attached, manager connected). `verify_cmd`
  alone (`RUNNING` service) is not enough.
- Linux profiles now fail closed when the live pipeline or the
  `lz_canary_exec`/`lz_canary_eicar` marker is missing: osquery requires an
  active `process_events` publisher, auditd requires `auditctl` rules plus
  enabled audit, Falco requires a live process and loaded rule set with the
  local memfd/canary rule, and Wazuh requires `Connected to the server`.
  Falco's live configuration and result are recorded in
  [`docs/edr-coverage-matrix.md`](../docs/edr-coverage-matrix.md).
- Detection evidence is classified as `blocked`, `alerted`,
  `telemetry_only` or `absent`; missing/unavailable telemetry fails closed.
  `telemetry_only` is partial coverage and is never promoted as clean.
- An independent `ground_truth_cmd` sensor confirms execution when
  configured. If ground truth is silent the verdict is `test_failed`.
- The oracle waits a configurable dwell window before collecting evidence.
  Snapshot/restore is per candidate by default on WinBox.
- Every decision records a matrix row: technique x sensor x version x policy
  x cloud connectivity plus state, verdict, canary and ground truth. Use
  `beacon_mutate matrix [run_id]` to print rows from stored reports.

The catalogue currently contains 31 profiles (17 Windows, 14 Linux). New
profiles must declare the oracle measurement fields above so they can be
compared in the same matrix. Linux Docker mutation targets use the
BlackSandBeacon v4 source (`target: blacksandbeacon`) and share the same
oracle gates; host-level audit/eBPF profiles still require a host-capable
lab node rather than an ordinary unprivileged container.

## Published coverage matrix

Rows, the row schema, measurement classes and configuration caveats are
published in [`docs/edr-coverage-matrix.md`](../docs/edr-coverage-matrix.md).
The catalogue is implementation coverage (`catalogue`); the Linux WhiteWraith
table is an exploratory `baseline_exploratory`; a promoted row must be
`oracle_measured` through the fail-closed oracle with positive control and
independent ground truth where configured.

## WhiteWraith evaluation

The Linux profiles were exercised with WhiteWraith compile-on-victim profiles
A/B/C in a privileged Docker gym. Default osquery and auditd configurations
produced no events or alerts and did not block execution. That table is a
`baseline_exploratory` record, not measured oracle coverage; the full matrix,
live evidence and caveats are in
[`docs/whitewraith-edr-lab.md`](../docs/whitewraith-edr-lab.md). The newer
BlackSandBeacon v4 compile-on-victim diagnostic on Falco 0.45.2 (live
modern_ebpf + local memfd/canary rule) observed `memfd_create proc=beacon-bw`
and is recorded as a non-promoted `alerted` diagnostic in
[`docs/edr-coverage-matrix.md`](../docs/edr-coverage-matrix.md).

Verification uses pure-shell `/proc/*/comm` checks for Linux profiles because
minimal Docker images often omit `pgrep`/`pkill`. Kernel audit/eBPF profiles
still require host-level capabilities outside an ordinary container.

## Rotation

Run `edr uninstall <current>` before `edr install <next>`. Pair telemetry
sensors (`sysmon`, `osquery-linux`) with a detection engine when measuring
detection coverage; keep manager containers (`edr manager wazuh-linux`) up
before enrolling agents.
