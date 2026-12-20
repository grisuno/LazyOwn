# Windows foothold handoff chains

Windows delivery contracts for the gym and lab targets: two-stage beacon
loaders, hypervisor-aware post-exploitation and PHP webshell sessions.
Every chain is declarative (`chains/*.yaml`) and reuses the Atomic spec
catalogue (`exploits/*.yaml`) rather than embedding shell strings.

## Chains

| Chain | Purpose |
|-------|---------|
| `chains/apt_compressloader_beacon.yaml` | Compressed two-stage Windows beacon: scan, SMB/RDP mapping, loader staging, VirtIO-FS upload, SYSTEM launch, posture and evidence. |
| `chains/apt_linux_blacksandbeacon.yaml` | Linux BlackSandBeacon delivery from a foothold. |
| `chains/apt_cacti_http2shell.yaml` | Cacti 4 `http2shell` GET-parameter PHP command shell chain. |
| `chains/apt_winbox_hyperloader.yaml` | WinBox guest WHvP isolation probe after a SYSTEM foothold. |
| `chains/gym_winbox_desktop_vnc.yaml` | WinBox desktop capture and view-only RFB server. |
| `chains/gym_metasploitable_ms2_desktop_vnc.yaml` | MS2 desktop capture chain with a `c2_ready` step (`c2_server start`). |

## Handoff flow

`modules/lazy_handoff.py` is the single control plane:

1. `maybe_beacon_handoff` is called from `auto_pwn`, the loop and the chain
   runner after a Windows shell is confirmed. `already_handed_off` prevents
   duplicates with a marker under `sessions/`.
2. When `sessions/loader4.exe` or `sessions/payload.bin` are missing,
   `_run_chain_prep` runs the delivery-prep steps of
   `apt_compressloader_beacon` detached:
   `lazyown.py --headless --run-chain`, transcript in
   `sessions/chain_prep_<host>.log`, polled up to 30 minutes.
3. `_deploy_windows_beacon_winbox` uploads the loader over VirtIO-FS and
   launches it as SYSTEM. Non-lab Windows targets answer `deliver=winrm`
   guidance only; no loader is pushed.
4. `_run_hyperloader_probe` checks WHvP isolation afterwards through the
   `winbox_hyperloader_whvp` Atomic spec. Gate:
   `loop_windows_hyperloader` (four places, same flag name).

The `WINDOWS_LOADER_KNOB` constant names the loader artefact pair; the
`c2_ready` chain step guarantees the C2 is accepting tasking before the
delivery step runs.

## Mutation fallback and Blister sequence

`_deliver_windows_beacon` tries CompressLoader, CVE-2022-22077, `beacon.exe`
then the sandboxed mutation engine when `loop_windows_mutation_fallback` is
enabled. The mutation stage is documented in
[`docs/beacon-mutation.md`](beacon-mutation.md).

After a Windows beacon checks in, `finish_beacon` runs `beacon_loop` with an
explicit Windows platform derived from target OS evidence. The Windows
privilege-escalation ladder is `bof:probofs_sudo` followed only after a
matching result record by `blister:load`. `modules.blister_support`
materializes both commands to reachable relay URLs, stages
`bofs/blister.sys`, and `lazy_handoff` passes the resolved platform into
`BeaconLoopConfig`. On WinBox with Secure Boot enabled and `testsigning`
disabled, the `blister_loader` BOF runs but kernel driver loading returns
error `577` (`ERROR_INVALID_IMAGE_HASH`).

## Webshell session

`modules/webshell_session.py` exposes `HttpCmdSession` and
`session_for_target` for GET-parameter PHP shells (the Cacti 4http2shell
style). Both `alive()` and `run()` work through the HTTP channel, so the
session is a first-class fallback before Docker:

- `bof_delivery._atomic_session` uses it as last fallback.
- `atomic_exploit_bridge.interactive_shell` uses it after `php2shell`.
- `lazy_handoff._handoff_worker` uses it to task the guest.

## Related addons and specs

- `lazyaddons/cacti_http2shell.yaml`, `exploits/cacti_4http2shell.yaml`
- `lazyaddons/hyperloader.yaml`, `exploits/winbox_hyperloader_whvp.yaml`
- `lazyaddons/beacon.yaml`, `exploits/winbox_defender_posture.yaml`,
  `exploits/winbox_eventlogs_evidence.yaml`
- `modules/bof_delivery.py` Windows BOF path, `modules/atomic_exploit_bridge.py`

## Tests

- `tests/test_lazy_handoff.py`
- `tests/test_webshell_session.py`

Related: [`skills/winbox/SKILL.md`](../skills/winbox/SKILL.md),
[`docs/lab-gym-toolkit.md`](lab-gym-toolkit.md),
[`docs/beacons-linux-bof.md`](beacons-linux-bof.md),
[`bofs/README.md`](../bofs/README.md).
