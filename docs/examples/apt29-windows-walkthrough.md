# Use case: simulating APT29 against a Windows infrastructure

End-to-end operator walkthrough that emulates APT29 (Cozy Bear / Nobelium,
SVR) TTPs against a disposable Windows estate with LazyOwn, then proves the
value of the run in two directions at once: offensive success criteria
(SYSTEM access, technique coverage) and defensive detection coverage
(Sigma/Suricata hits, honeytoken trips, event-log noise profile).

Everything happens inside the isolated WinBox lab (`modules/winbox_gym.py`),
so nothing touches production. The same flow works against a real
authorized Windows range by pointing `rhost` at it — every command reads
its target from `payload.json` by default.

Mapping of APT29 phases to LazyOwn surfaces:

| APT29 phase (MITRE) | LazyOwn surface |
|---|---|
| Initial access — spearphishing attachment (T1566.001) | `apt_playbook` phase table (manual test), phishing simulator in the C2 |
| Supply chain compromise (T1195.002) | playbook phase (manual), masquerade/decoy validation |
| Execution — PowerShell (T1059.001) | `emulate` atomic runner, `apt_chain` steps |
| Persistence — registry run keys / scheduled tasks | `apt_playbook run apt29`, WinBox guest exec |
| Credential access — LSASS / Kerberoasting | `apt_playbook run apt29`, `kerberos_build`, BOF delivery |
| Lateral movement — SMB/WMI | `apt_chain apt_winbox_windows`, `lazyevilwimrm`/`lazypsexec` |
| Collection & exfil | `lazyoob` callback canary, `cloud_exfil` queue (lab only) |
| Detection engineering | `detection_kit`, `honeytokens`, `deception`, `winbox eventlogs` |

## 0. Prerequisites

- Linux operator host with Docker (the WinBox lab builds a QEMU Windows VM).
- LazyOwn checked out; `payload.json` present (`python3 lazyown.py --headless
  -c help` must answer).
- ~40 GB free disk for the Windows guest image and snapshots.
- An authorization note in `scope` (even for the lab — make the guard real:
  `scope add 127.0.0.0/8 192.168.0.0/16`).

## 1. Bring the Windows estate up

```bash
# Full idempotent bootstrap: prereqs, ISO, offline VM build, snapshot, up
winbox up
winbox status          # readiness, VM state, guest IP
winbox resolve         # print the guest IP for the next step
```

`winbox up` heals a mid-install interruption by itself (it completes the
remaining winbox phases instead of dying); the first run downloads the ISO
and can take an hour, later runs are minutes.

Bind the engagement target so every later command reads it from config
instead of accepting it as an argument:

```bash
assign rhost <guest_ip>
check_rhost
```

## 2. Recon and fingerprint (banner claims get verified, not trusted)

```bash
lazynmap                       # writes sessions/scan_<rhost>.nmap.xml
auto_populate                  # XML -> world model
facts_show
ss                             # CVE context per service; annotates each
                               # banner with a confirmed/masked/contradicted
                               # verdict (behavioral double-check)
nmap -Pn -sV -p445,139,3389 --script smb-os-discovery.nse,rdp-ntlm-info <rhost>
```

Expect the Windows guest to answer SMB (445) and RDP (3389); the
`behavior_id` verdicts are what keeps the planner from trusting a banner
that a decoy or tarpit wrote.

## 3. Foothold

```bash
atomic_exploit                 # YAML catalogue sweep from the scan triggers
atomic_shell --interactive     # multiplexed session; REPL only with a TTY
```

The WinBox guest exposes a guest-agent session as SYSTEM
(`winbox exec whoami`); `atomic_shell` adopts it when the agent path is
available. A root/SYSTEM prompt here is the "foothold" milestone of the
emulation — in a real engagement you would record the primitive, not
re-exploit it later (the retester works from citations and probes).

## 4. Emulate the APT29 playbook

```bash
apt_playbook info apt29        # phases, techniques, atomic tests
apt_playbook validate apt29    # what can actually run here
apt_playbook run apt29         # generates playbooks/attack_plan YAML
atomic_emulate --target <rhost> --playbook apt29 --platform windows
```

`atomic_emulate` executes the emulated techniques through the working
session, one Atomic test at a time, and stages
`sessions/atomic_emulate_<rhost>_<ts>.json` with per-technique outcomes.
Manual-only phases (spearphishing attachment, supply chain compromise)
are reported as `manual` — run their detection validation instead of
skipping them silently.

Golden path in one command (recon -> SMB/RDP map -> sweep -> SYSTEM ->
posture -> playbook -> evidence -> snapshot):

```bash
apt_chain apt_winbox_windows
```

## 5. Lateral movement rehearsal (optional, needs a second host)

```bash
# Samba AD lab container (~90s boot, Kerberos/LDAP/SMB)
lab start ad-lab
gym start winbox_windows_apt   # scored scenario with the chain auto-launched
apt_chain apt_ad_lab
```

Credential staging stays in the payload (`ruserlogin`/`rpassword`) — the
SSH/webshell primitives read them from there; nothing hardcodes creds.

## 6. Prove the detections (the point of the exercise)

```bash
# Build the detection kit (Sigma + Suricata + MISP) and check hits
python detection_kit/build_kit.py <version>
detection_kit/dist/...         # import rules into your SIEM/IDS stack

# Plant canary tripwires the emulation should trigger
honeytokens plan && honeytokens plant
honeytokens watch start
deception status

# What did the guest log about the run?
winbox eventlogs --since 1h --max 50
winbox net                     # connections the guest saw
winbox av status               # Defender verdicts on dropped artefacts
```

A good APT29 emulation report pairs every technique with the telemetry it
should have produced: Sysmon EID 1/3/11, security 4624/4672/4688, the
honeytoken alert in `sessions/deception_alerts.jsonl`, and any Sigma rule
that fired. Techniques with no matching detection are the actual finding —
open issues against the detection kit, not the playbook.

## 7. Cleanup and evidence

```bash
atomic_clean                   # soft: attacker artefacts off the target
atomic_clean --hard -y         # also stops/removes the lab container
winbox snapshot post-engagement
create_session_json            # C2 session report
lazy_sync                      # graphs -> world model and objectives
```

Loot, reports and logs under `sessions/` are evidence and are kept; the
cleanup pass only removes attacker staging doubles and guest-side drops.

## Report skeleton

1. Executive: emulated APT29 post-compromise chain against a Windows
   estate; X/Y techniques executed, Z detections validated.
2. Per-phase table (phase, technique, atomic id, outcome, telemetry seen).
3. Detection gaps with the Sigma rules that would close them.
4. Opsec notes: what the guest logged, which artefacts survived, what a
   real defender would have caught and when.
5. Restitution: cleanup report (`atomic_clean`) + snapshot state.
