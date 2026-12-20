# WhiteWraith and Linux EDR evaluation lab

WhiteWraith (`external/.exploit/whitewraith`) is the Linux compile-on-victim
differential detection harness used to measure whether the Linux EDR profiles
in `edrs/` observe or stop in-memory C execution. The repository is kept
outside version control because `external/.exploit` is ignored.

## WhiteWraith profiles

| Profile | Mechanism | Observable signals |
|---|---|---|
| `A` `cvm-interp` | CVM v2 bytecode on the interpreter | no executable mapping; CVM magic in heap; toolchain process chain |
| `B` `cvm-jit` | CVM v2 bytecode on the baseline JIT | anonymous RWX JIT mapping; CVM magic; toolchain process chain |
| `C-exec` `elf-exec` | Native ELF via `execveat(memfd)` | `/memfd:ww-elf` executable image; toolchain process chain |
| `C-reflect` `elf-reflect` | Native ELF via reflective loader | anonymous RX region; `mprotect` W to X; toolchain process chain |

Every run writes a manifest and artifact pack under
`artifacts/<scenario>/<timestamp>/<profile>/`: `manifest.json`, optional
signature, `strace.log`, `launcher_events.jsonl`, `tasking.bin` and
`dump/` memory/source artifacts.

## Build and run

WhiteWraith needs Linux, `gcc`, `make`, Python 3.11+, `strace` and the sibling
toolchain sources (`miniGCC`, `ld`, `cvm2`). On this workstation the toolchain
lives at `/home/grisun0/src_note/c/boot/repo`:

```sh
cd external/.exploit/whitewraith
make TOOLS=/home/grisun0/src_note/c/boot/repo
make TOOLS=/home/grisun0/src_note/c/boot/repo tools
python3 bin/ww run --scenario scenarios/S01_compile_on_victim --sign
python3 bin/ww report --scenario S01
python3 bin/ww validate --scenario S01
```

The signed S01 run completed with exit code 0 for all four profiles. The
differential matrix reported:

| Signal | A | B | C-exec | C-reflect |
|---|---|---|---|---|
| `anon_exec_regions` | 0 | 1 | 0 | 1 |
| `anon_rwx_regions` | 0 | 1 | 0 | 0 |
| `memfd_exec_regions` | 0 | 0 | 1 | 0 |
| `elf_magic_non_vdso` | 0 | 0 | 1 | 1 |
| `cvm_magic` | 1 | 1 | 0 | 0 |
| `canary_in_memory` | 1 | 1 | 1 | 1 |
| `mprotect_exec` | 0 | 0 | 0 | 1 |
| `exec_from_memfd` | 0 | 0 | 1 | 0 |
| `proc_execs` | ww_launch, minigcc, ld, cvm | ww_launch, minigcc, ld, cvm | ww_launch, minigcc, ld, memfd:ww-elf | ww_launch, minigcc, ld |

`ww validate --scenario S01` passed every declared contract, YARA, Sigma and
Suricata expectation. `WW_CVM_Module` matched A/B, `WW_InMemory_ELF_WW`
matched C-exec/C-reflect, `sigma:ww_memfd_exec` matched C-exec only and
`sigma:ww_compile_on_victim` matched the process chain on every profile.
That last result is a technique-invariant detection: changing artifact bytes,
XOR keys or jitter cannot remove a rule that detects the process chain.
`WW_InMemory_ELF` had its documented `[vdso]` known false positive on A/B.
Falco, Zeek, capa and Volatility returned `SKIP` because those engines were
not installed; Suricata validation is content-level when the binary is
missing.

## Linux EDR profiles

`edrs/` contains 31 profiles: 17 Windows and 14 Linux. The Linux profiles
evaluated live in this lab were the original six:

| Profile | Install source | Default telemetry | Blocking |
|---|---|---|---|
| `osquery-linux` | osquery GitHub DEB | SQL process/file/socket snapshots; events disabled by default in containers | No |
| `auditd-linux` | `builtin://auditd` | Kernel audit syscall records when host rules/capabilities exist | No |
| `wazuh-linux` | Wazuh agent DEB | HIDS agent; FIM/log/rootcheck depending on manager and config | No |
| `crowdsec-linux` | CrowdSec bootstrap script/DEB | Log/behaviour scenarios and IP decisions | Not process prevention |
| `clamav-linux` | `builtin://clamav` | File/content malware signatures | No |
| `suricata-linux` | `builtin://suricata` | Network IDS signatures and flow/HTTP/DNS/TLS metadata | IDS by default |

Additional Linux catalogue entries added for coverage:
`falco-linux`, `tetragon-linux`, `tracee-linux`, `aide-linux`,
`rkhunter-linux`, `snort-linux`, `zeek-linux` and `auditbeat-linux`.
`falco-linux` was later exercised live with BlackSandBeacon v4 (Falco 0.45.2,
privileged `debian:trixie-slim`, modern_ebpf engine, local
`LZ Lab Memfd Or Canary` rule scoped to non-host containers): a real
`beacon_mutate run blacksandbeacon_bw_low_noise --edr falco-linux` run invoked
the local llama.cpp model (three valid LLM recipes, one malformed YAML),
compiled and checked in four candidates through LazyOwn C2, completed
`beacon_loop` with `verdict=success`, and was detected by Falco's default
`Executing binary not part of base image` rule (`state=alerted`,
`accepted=false`). That real run is recorded in
[`docs/edr-coverage-matrix.md`](edr-coverage-matrix.md); it is not a clean or
promoted row. The other eBPF entries remain fail-closed catalogue profiles
until they pass the same live health and canary gates. New Windows entries:
`velociraptor`, `winlogbeat`, `suricata-windows`, `sophos`, `cortex-xdr`,
`trellix` and `blackberry-cylance`. Tenant-generated paid/trial installers use
placeholder URLs and must be edited in the operator console before
installation.

`auditd-linux` now ships the concrete host rules required for process and
memory representation coverage:

```
-a always,exit -F arch=b64 -S execve,execveat -k exec_chain
-a always,exit -F arch=b64 -S memfd_create -k memfd
-a always,exit -F arch=b64 -S init_module,finit_module -k driver_load
```

The `auditd-linux` health check runs `auditctl -l` and expects `exec_chain`
plus enabled audit; when the container cannot load the rules, the oracle fails
closed instead of reporting a clean miss. `osquery-linux` now configures a
`process_events` schedule and checks that the event publisher is active.
Falco's health check requires a live process and loaded rule set, and its
telemetry-mode canary requires `lz_canary_exec` to reach the log before
candidate promotion; silent pipelines return `inconclusive`.

All Linux profiles use pure-shell `/proc/*/comm` process checks for
`verify_cmd`/`uninstall_cmd` because slim `debian:bookworm-slim` images do
not ship `pgrep` or `pkill`. The verify fix was validated in the lab.

`edr` resolves Docker gym containers (`lazyown-lab-*`, `lazyown-range-*`,
manual `php2shell-target`) and executes commands with `docker exec` and
uploads with `docker cp`. Profile platform filters machine selection, so a
Linux profile is not accidentally installed on a WinBox Windows guest.

## Live differential test

An ephemeral privileged `debian:bookworm-slim` container named
`lazyown-lab-wwtest` was built with `build-essential`, `strace`, Python 3,
`openssh-client` and WhiteWraith built from source. WhiteWraith S01 ran
inside the container with `ww_rc=0` for all profiles.

### osquery-linux

`osquery-linux` installed the debs from the profile path and the daemon was
verified `RUNNING`. Before and after a full WhiteWraith S01 run,
`/var/log/osquery/osqueryd.results.log` stayed at 0 bytes and no alert was
produced. Attempts to enable event publishers inside the container showed the
container limits:

- Audit publisher: no usable rules/audit access.
- BPF publisher: `Failed to create the function tracer` because tracefs was
  unavailable in the container.
- `osqueryi` warned that event-based tables were disabled.

Result: default osquery telemetry is blind to WhiteWraith in an ordinary
Docker gym; it reports a process snapshot only when queried while a process
is alive.

### auditd-linux

`auditd-linux` installed, started and verified `RUNNING`. With default rules,
`ausearch -ts recent -m EXECVE` returned `<no matches>` after WhiteWraith
S01. Adding an `execve,execveat` rule with `auditctl` returned
`Operation not permitted` even in the privileged container because the audit
subsystem is not namespaced and needs host-level capabilities. WhiteWraith
still exited 0 with no audit events.

### Result matrix (measurement class: `baseline_exploratory`)

| EDR profile | A (interp) | B (JIT) | C-exec (memfd) | C-reflect | Stop/block |
|---|---|---|---|---|---|
| `osquery-linux` (default) | no detection (publishers disabled) | no detection (publishers disabled) | no detection (publishers disabled) | no detection (publishers disabled) | no |
| `auditd-linux` (container default) | no detection (audit EPERM) | no detection (audit EPERM) | no detection (audit EPERM) | no detection (audit EPERM) | no |
| `clamav-linux` | no detection | no detection | no detection | no detection | no |
| `suricata-linux` | no detection (no network in S01) | no detection (no network in S01) | no detection (no network in S01) | no detection (no network in S01) | no |
| `wazuh-linux` | no detection (no manager/audit rules) | no detection (no manager/audit rules) | no detection (no manager/audit rules) | no detection (no manager/audit rules) | no |
| `crowdsec-linux` | no detection (no log sources) | no detection (no log sources) | no detection (no log sources) | no detection (no log sources) | IP ban only |

The evaluated agents are telemetry/detection agents, not kernel prevention
hooks. In default Docker gym configurations, these six profiles produced no
detection for the evaluated WhiteWraith profiles. This is a recorded lab
baseline for those six configurations, not a claim about Linux EDR products
outside it.

## Published coverage matrix

The public, versioned form of these results is
[`docs/edr-coverage-matrix.md`](edr-coverage-matrix.md). A measured row is
only valid for its sensor/version/policy/cloud/runtime row; the exploratory
baseline above predates the fail-closed oracle and is labelled
`baseline_exploratory`. Rows from the oracle carry `measurement_class:
oracle_measured` and `oracle_scope: lab_only`. The oracle has feedback only
inside the controlled lab, and telemetry is retained even when no alert
fires, so mutation does not erase already-recorded activity or network
metadata (wire encryption hides payloads, not timing and metadata).

## Oracle measurement contract

The mutation oracle no longer treats "no alert delta" as clean. Every
candidate runs after these gates:

1. **Mandatory positive control.** A harmless EICAR canary and child process
   (or the profile `canary_cmd`) must be observed by the EDR. A silent canary
   is `inconclusive`, never `clean`.
2. **Telemetry pipeline liveness.** `verify_cmd` only proves the service is
   `RUNNING`; `telemetry_health_cmd` must prove rules loaded, publishers
   active, eBPF probes attached or the manager connected.
3. **Fail-closed gate.** Empty, failed, permission-denied or unavailable
   telemetry cannot produce a clean verdict. The absence of alerts is not
   evidence of absence of detection.
4. **Four detection states.** `blocked`, `alerted`, `telemetry_only` and
   `absent` are recorded distinctly. `telemetry_only` proves the sensor saw
   the candidate even when no alert fired; it is partial coverage and is not
   promoted as clean.
5. **Dwell window and snapshot isolation.** Wait the configurable dwell
   (`loop_windows_mutation_dwell_sec`, default 20 seconds) before the verdict.
   WinBox snapshot/restore is per candidate by default; opt out only with
   `loop_windows_mutation_snapshot: false`.
6. **Independent ground truth.** A second sensor (`ground_truth_cmd` or
   payload `loop_windows_mutation_ground_truth_cmd`) must observe execution
   when configured. If ground truth sees the behavior and the EDR does not,
   that is a real miss; if neither sees it, the test failed (`test_failed`).
7. **Matrix, not binary.** `beacon_mutate matrix [run_id]` prints rows with
   technique, sensor, version, policy, cloud connectivity, state, verdict,
   canary and ground-truth evidence. A clean result is valid only for that
   recorded configuration.

Coverage work for future lab runs:

- Linux: prefer host-level VM/eBPF nodes rather than unprivileged containers
  for audit/eBPF profiles; keep the three concrete auditd rules; correlate
  process ancestry (`gcc`/`ld`/`cvm`/`memfd:ww-elf`) with memory and file
  events.
- Windows: add Sysmon Event IDs 1/6/7/11/13/25, ASR rules, tamper protection,
  HVCI and vulnerable-driver blocklist; `testsigning` off is the desired
  mitigation state, so the Blister 577 is evidence of enforcement rather than
  a lab failure.
- Network: add S01-like scenarios with real traffic, JA3/JA4 TLS
  fingerprinting, beacon periodicity/jitter analysis and DoH detection. Wire
  encryption hides payloads, not timing and metadata.
- Memory: YARA over process memory, RWX region enumeration, Volatility and
  cross-sensor correlation of toolchain + memfd + exec-from-fd + outbound
  connection.

If the lab adds the matching telemetry/rules:

- `auditd` with host-loaded `execve,execveat` rules catches `/memfd:` on
  `C-exec` and the `/proc/self/fd/*` toolchain launches across A/B/C.
- osquery with host eBPF/audit publishers and `process_events` scheduled
  queries catches the process chain; its `file_events`/process tables can
  also capture canary/path indicators if configured.
- Falco/eBPF with the WhiteWraith `ww_memfd_exec` rule catches `C-exec`.
- Memory scanners or YARA over process memory catch `WW_CVM_Module` (A/B) and
  `WW_InMemory_ELF_WW` (C-exec/C-reflect); B additionally exposes anonymous
  RWX, C-reflect exposes anonymous RX plus W to X `mprotect`.
- Suricata catches cleartext WWT1 tasking only when it crosses the network;
  S01 is local and does not.
- Wazuh/CrowdSec need audit/process/log sources or scenario rules; default
  installs do not observe `memfd` or in-memory JIT.

## Reproduction notes

1. Start a privileged Docker gym/container with the WhiteWraith source and
   toolchain sources mounted, then build:
   `make TOOLS=/tools && make TOOLS=/tools tools`.
2. Install a Linux EDR profile with `edr start <name> <machine>` or through
   the relevant `edrs/<name>.yaml` `install_cmd`.
3. Run `python3 bin/ww run --scenario scenarios/S01_compile_on_victim` inside
   the container.
4. Compare `ww report --scenario S01`, `ww validate --scenario S01`, and the
   EDR `detect_cmd` query before and after.
5. Remove the temporary container after the run.

The WhiteWraith S01 run did not wire Falco, Tetragon, Tracee, Zeek, capa or
Volatility engines into its live run. A later BlackSandBeacon v4
compile-on-victim diagnostic did wire Falco 0.45.2 (modern_ebpf plus the local
`LZ Lab Memfd Or Canary` rule) in a privileged container: the canary and
pipeline health passed, independent `/proc/*/cmdline` ground truth observed
the candidate, and Falco logged `memfd_create proc=beacon-bw` (non-promoted
`alerted` result; see [`docs/edr-coverage-matrix.md`](edr-coverage-matrix.md)).
Tetragon, Tracee, Zeek, capa and Volatility remain catalogue/fail-closed until
live host-capability validation; `auditd-linux` ships the concrete host rules
and its health gate requires them to be loaded with audit enabled.
