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
  host), `processes`, `notes`, `free_tier`, `detect_cmd`, `detect_patterns`.
- `install_cmd` supports the `{manager_host}` placeholder (substituted with
  the orchestrator `edr.manager_host` or `--host`). Installers that do not use
  the placeholder do not require a manager host.
- `agent_url: builtin://<name>` marks a package-manager-only Linux profile
  (for example `builtin://auditd`): the shell skips the host download and
  upload, and `install_cmd` runs inside the selected Docker gym.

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
- Free/open-source slots added: `sysmon`, `osquery`, `crowdsec`,
  `wazuh-linux`, `osquery-linux`, `crowdsec-linux`, `clamav-linux`,
  `suricata-linux`, `auditd-linux`.

## WhiteWraith evaluation

The Linux profiles were exercised with WhiteWraith compile-on-victim profiles
A/B/C in a privileged Docker gym. Default osquery and auditd configurations
produced no events or alerts and did not block execution; the full matrix,
live evidence and caveats are in
[`docs/whitewraith-edr-lab.md`](../docs/whitewraith-edr-lab.md).

Verification uses pure-shell `/proc/*/comm` checks for Linux profiles because
minimal Docker images often omit `pgrep`/`pkill`. Kernel audit/eBPF profiles
still require host-level capabilities outside an ordinary container.

## Rotation

Run `edr uninstall <current>` before `edr install <next>`. Pair telemetry
sensors (`sysmon`, `osquery-linux`) with a detection engine when measuring
detection coverage; keep manager containers (`edr manager wazuh-linux`) up
before enrolling agents.
