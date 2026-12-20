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
`WW_InMemory_ELF` had its documented `[vdso]` known false positive on A/B.
Falco, Zeek, capa and Volatility returned `SKIP` because those engines were
not installed; Suricata validation is content-level when the binary is
missing.

## Linux EDR profiles

`edrs/` now contains six Linux Docker gym profiles in addition to the Windows
profiles:

| Profile | Install source | Default telemetry | Blocking |
|---|---|---|---|
| `osquery-linux` | osquery GitHub DEB | SQL process/file/socket snapshots; events disabled by default in containers | No |
| `auditd-linux` | `builtin://auditd` | Kernel audit syscall records when host rules/capabilities exist | No |
| `wazuh-linux` | Wazuh agent DEB | HIDS agent; FIM/log/rootcheck depending on manager and config | No |
| `crowdsec-linux` | CrowdSec bootstrap script/DEB | Log/behaviour scenarios and IP decisions | Not process prevention |
| `clamav-linux` | `builtin://clamav` | File/content malware signatures | No |
| `suricata-linux` | `builtin://suricata` | Network IDS signatures and flow/HTTP/DNS/TLS metadata | IDS by default |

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

### Result matrix

| EDR profile | A (interp) | B (JIT) | C-exec (memfd) | C-reflect | Stop/block |
|---|---|---|---|---|---|
| `osquery-linux` (default) | missed | missed | missed | missed | no |
| `auditd-linux` (container default) | missed | missed | missed | missed | no |
| `clamav-linux` | missed | missed | missed | missed | no |
| `suricata-linux` | missed (no network in S01) | missed | missed | missed | no |
| `wazuh-linux` | missed without manager/audit rules | missed | missed | missed | no |
| `crowdsec-linux` | missed without log sources | missed | missed | missed | IP ban only |

The evaluated agents are telemetry/detection agents, not kernel prevention
hooks. In default Docker gym configurations, WhiteWraith evades all of them.

## What would detect WhiteWraith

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

The experiment did not wire Falco, Zeek, capa or Volatility engines; adding
`falco-linux` and host-level audit rules is the next step for live kernel
detection rather than the default telemetry-only Docker profiles.
