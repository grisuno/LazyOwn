---
name: edr-bypass-re
description: Authorized EDR/AV telemetry analysis and lab evasion evaluation for Windows hosts: identify endpoint defense surfaces, collect alerts, and test countermeasure classes in an isolated gym.
---

# EDR Bypass and Telemetry Evaluation

Use only inside an authorized lab VM (WinBox/WinBox gym) or written engagement scope. The deliverable is evidence: which defense telemetry fired, on which technique, and whether a countermeasure class changed it.

## Lab workflow

1. Inventory defenses on the guest: security services, drivers/filters, Defender/AppLocker posture, event-log providers. Use `edr_detect`, `winbox av status`, `winbox applocker status`, `winbox eventlogs`.
2. Identify the EDR profile from `edrs/<name>.yaml` (`wazuh`, `elastic-defend`, `limacharlie`, `defender`, `falcon`, `sentinelone`, `heimdal`).
3. Baseline one benign execution and record whether any alert/event appears.
4. Test one technique class at a time; after each run capture guest event logs and EDR console output, then record the observation with `apt_distil edr`.
5. Keep the scenario fingerprint consistent (gym + stack + EDR) so repeated epochs compare the same environment.

## Telemetry surfaces

- User-mode hooks: ntdll/API hooks and AMSI providers.
- Kernel callbacks: process/thread/image/registry notifications.
- ETW/ETW-TI providers and Sysmon event IDs.
- Network/console alerts from the EDR manager.

## Countermeasure classes to evaluate

- Fresh ntdll mapping and direct/indirect syscall stubs.
- AMSI/ETW provider obstruction or clean-copy loading.
- Sleep obfuscation, call-stack spoofing and legitimate trigger chains.
- Payload loader choices from the existing lazyaddons; test one variable at a time.

## Completion checks

- Each technique has a result: alert fired, blocked, or no alert observed, with source.
- No hostname/IP/credential is copied outside the lab report.
- Negative results are recorded; they are evidence too.
