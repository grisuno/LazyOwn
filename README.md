# LazyOwn RedTeam Framework with AI agents, Linux BOF beacon, YARA+Nuclei marketplace

<img width="862" height="862" alt="image" src="https://github.com/user-attachments/assets/6157c084-c743-4042-bd91-f8d2cc6a194c" />

[![stars](https://img.shields.io/github/stars/grisuno/LazyOwn?style=social)](https://github.com/grisuno/LazyOwn/stargazers)
[![release](https://img.shields.io/github/v/release/grisuno/LazyOwn?include_prereleases&logo=github)](https://github.com/grisuno/LazyOwn/releases)
[![docker](https://img.shields.io/badge/docker-ghcr.io%2Fgrisuno%2Flazyown-blue?logo=docker)](https://github.com/grisuno/LazyOwn/pkgs/container/lazyown)
[![ci](https://github.com/grisuno/LazyOwn/actions/workflows/ci.yml/badge.svg)](https://github.com/grisuno/LazyOwn/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)
[![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/grisuno/LazyOwn)

> **1101 CLI commands. Multi-operator C2. 838 MCP tools for AI agents. Open-source C2 with Linux native C BOF support + built-in YARA/Nuclei marketplaces.**

## Install in one command

```bash
curl -fsSL https://raw.githubusercontent.com/grisuno/LazyOwn/main/bootstrap.sh -o /tmp/bootstrap.sh \
  && bash /tmp/bootstrap.sh
```

| Try in 60 seconds (no install) | Golden path (every engagement) | One-command auto-pwn |
|---|---|---|
| `docker run -it ghcr.io/grisuno/lazyown:latest` | `ping > lazynmap > auto_populate > facts_show > recommend_next` | `auto_loop --target 10.10.11.5` |

<img width="1505" height="868" alt="image" src="https://github.com/user-attachments/assets/a39570b5-8062-4448-a83e-b1609cc60f82" />


First victory in 5 minutes: [`TUTORIAL_5_MINUTES.md`](TUTORIAL_5_MINUTES.md) · Full walkthrough: [`QUICKSTART.md`](QUICKSTART.md) (5 min) · 80/20 guide: [`ESSENTIALS.md`](ESSENTIALS.md) · HTB end-to-end: [`docs/examples/htb-lame-walkthrough.md`](docs/examples/htb-lame-walkthrough.md) · Honest comparison: [`COMPARISON.md`](COMPARISON.md)

### Doc

Automated by [readmenator](https://grisuno.github.io/LazyOwn/readmenator-maps/index.html) (pip install readminator)

[https://grisuno.github.io/LazyOwn](https://grisuno.github.io/LazyOwn)

<img width="1913" height="963" alt="image" src="https://github.com/user-attachments/assets/798fd75b-db6c-4443-a7bd-ed79788280ce" />

### Why LazyOwn vs Sliver / Havoc / Mythic / Caldera / Metasploit

| Capability | LazyOwn | Sliver | Havoc | Mythic | Caldera | Metasploit |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| Linux BOF support | yes | no | no | no | no | no |
| Source-compatible `datap` BOF API built into the C2 | yes | no | no | no | no | no |
| YARA + Nuclei marketplace built-in | yes | no | no | no | no | no |
| MCP server for AI agents (838 tools) | yes | no | no | no | no | no |
| LLM operator + multi-agent hive | yes | no | no | no | no | no |
| Multi-operator C2 + phishing engine | yes | partial | partial | partial | partial | partial |

Full table: [`COMPARISON.md`](COMPARISON.md). Found an error? Open an issue, we fix it.


```sh
 ██▓    ▄▄▄      ▒███████▒▓██   ██▓ ▒█████   █     █░███▄    █
▓██▒   ▒████▄    ▒ ▒ ▒ ▄▀░ ▒██  ██▒▒██▒  ██▒▓█░ █ ░█░██ ▀█   █
▒██░   ▒██  ▀█▄  ░ ▒ ▄▀▒░   ▒██ ██░▒██░  ██▒▒█░ █ ░█▓██  ▀█ ██▒
▒██░   ░██▄▄▄▄██   ▄▀▒   ░  ░ ▐██▓░▒██   ██░░█░ █ ░█▓██▒  ▐▌██▒
░██████▒▓█   ▓██▒▒███████▒  ░ ██▒▓░░ ████▓▒░░░██▒██▓▒██░   ▓██░
░ ▒░▓  ░▒▒   ▓▒█░░▒▒ ▓░▒░▒   ██▒▒▒ ░ ▒░▒░▒░ ░ ▓░▒ ▒ ░ ▒░   ▒ ▒
░ ░ ▒  ░ ▒   ▒▒ ░░░▒ ▒ ░ ▒ ▓██ ░▒░   ░ ▒ ▒░   ▒ ░ ░ ░ ░░   ░ ▒░
  ░ ░    ░   ▒   ░ ░ ░ ░ ░ ▒ ▒ ░░  ░ ░ ░ ▒    ░   ░    ░   ░ ░
    ░  ░     ░  ░  ░ ░     ░ ░         ░ ░      ░            ░
                 ░         ░ ░
```

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/Y8Y2Z73AV)


LazyOwn comes with ABSOLUTELY NO WARRANTY. This is free software, and you are  welcome to redistribute it under the terms of the GNU Affero General Public License v3.
See the LICENSE file for details about using this software.

 # LazyOwn RedTeam Framework v0.5.4

<img width="1916" height="1014" alt="image" src="https://github.com/user-attachments/assets/77540796-197b-4bc5-9217-52d764dc345f" />

<img width="1565" height="912" alt="image" src="https://github.com/user-attachments/assets/ada73e75-aa8c-450c-a276-6b680afc88e5" />

<img width="1565" height="912" alt="image" src="https://github.com/user-attachments/assets/6f566651-5d0c-4be2-955d-516aab48a1f2" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/f7b70e19-f16c-476c-9b65-06d426a25659" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/970189d3-22f4-4d83-913a-29c9f1e8987d" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/ef906bdf-ff6e-4872-941e-0d3b826deef0" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/cc1516f1-6921-4c3b-9f79-5e3161b3a887" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/75087602-cd9e-4478-9339-354dc1c2c59e" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/877b6e7e-2430-4e96-b168-ddbe1519c899" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/080e4cf5-cf25-4b54-a9ec-38e77a76a325" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/aec9f7b9-48cd-4b3d-8ad3-ae98eeff5c52" />

<img width="1862" height="903" alt="image" src="https://github.com/user-attachments/assets/898680c1-686c-4679-8b20-ba4ef815c0df" />


LazyOwn is a professional red team framework and Command & Control (C2) platform built for penetration testers, red teams, and security researchers. It delivers 1101 CLI commands, 130 aliases, 838 MCP tools for AI agents, a multi-operator web C2 dashboard, 235 YAML addon integrations and 57 Lua/YAML plugins covering the full kill chain across Linux, Windows, macOS, and BSD.

**New in this release:** integrated marketplace with YARA rules + Nuclei templates, `auto_loop` autonomous exploitation, `hunt` command for threat-informed recon, post-command tips engine, automatic session data encryption, gamified ELO/badges, and 7 new APT playbooks. Plus: `retry` resume of interrupted chains/loops (with a guarded `--sudo` mode), `chain_distill` to turn one loop trace into a reusable chain YAML, typed verb manifests for the planner, and every installed lazyaddon surfacing as a toggleable `addon:*` verb.

**Autonomous contracts update:** the loop is now administered by
`config/orchestrator.yaml` profiles (`default`, `stealth`, `lab`, `gym`),
chains support conditions, timeouts, retries, capture and sink tags, and
every exploit, emulation step, chain result and finding fans out through
one outcome bus. Metasploitable 2 ships with 46 indexed vectors, one
exploit and one chain each, including SQLi, XSS, CSRF, LFI/RFI, upload and
command injection. Lazyaddons opt in to git fast-forward updates with
`update: true`; every shipped addon is opted in.

I also integrated autonomous-operation contracts into the existing
flows (safety gate and planner frontier inside the daemon loop,
provider failover, evidence vault, db-backed finding retests).
I verify them through the usual verbs. Full contract:
`specs/autonomous_ops.md`.

## Quickstart in three commands

New here? This is the whole on-ramp. Full walkthrough: [`QUICKSTART.md`](QUICKSTART.md).

Fastest path (one-liner: clones into `~/LazyOwn`, installs, then asks whether
to start a normal `./run` session or the full `fast_run_as_r00t.sh` stack):

```bash
curl -fsSL https://raw.githubusercontent.com/grisuno/LazyOwn/main/bootstrap.sh -o /tmp/bootstrap.sh \
  && bash /tmp/bootstrap.sh
```

(One-command alternative: `curl -fsSL https://raw.githubusercontent.com/grisuno/LazyOwn/main/bootstrap.sh | bash`.)

If `~/LazyOwn` already exists, the installer asks whether to update in place, do a clean reinstall (backing up `payload.json` to `/tmp` first), use another directory, or abort.

Or step by step:

```bash
git clone https://github.com/grisuno/LazyOwn.git && cd LazyOwn
bash install.sh        # virtualenv + pinned dependencies + C2 certificates
./run                  # launches the shell; first run offers the setup wizard
```

The default install is light; add `--with-ml` for the heavy torch/CUDA stack, `--with-ollama` for the local LLM runtime, `--with-tools` for the common external binaries (forward them through the one-liner with `bash -s -- <flags>`). Dependencies are pinned in `requirements.txt` (cross-platform core) and `requirements-ml.txt` (optional ML); `pyproject.toml` is the single source of truth.

### Docker

For isolated, reproducible engagements, see [`lazyown-docker/README.md`](lazyown-docker/README.md).

```bash
cd lazyown-docker
./mkdocker.sh build
./mkdocker.sh run --vpn 1
```

### Autonomous loop and chains

The generic golden path no lab, no containers, one authorized target:

```bash
lazy_loop --target 10.10.10.5 --rounds 6 "gain initial access"
apt_chain apt_generic 10.10.10.5              # auto-discovered fallback chain runs itself on failure
apt_chain apt_generic 10.10.10.5 --dry-run    # plan check only
# multi-target: one loop per line of scope.txt, max 3 in flight:
auto_loop --targets-from-file scope.txt --max-concurrent 3 "gain initial access"
```

`apt_chain` is self-recovering by schema: steps accept
`pre_check` (skip the step early when a cheap predictor fails), steps
accept `parallel: true` (independent scans run concurrently), and
chains accept `fallback: <chain>` (a failed chain re-runs its fallback
with the same run id, reported as `fallback_used`). Repeated failures
can hand the objective to the model: `apt_chain ... --replan`.
Contract: [`docs/autonomous-loop.md`](docs/autonomous-loop.md).

The loop reads `config/orchestrator.yaml`; explicit flags still win.

```bash
lazy_loop --profile gym --target 172.17.0.2 "root the gym"
apt_chain gym_metasploitable_ms2_distcc_exec 172.17.0.2
apt_chain gym_metasploitable_ms2_distcc_exec 172.17.0.2 --dry-run
# something failed mid-chain? resume only what did not finish:
retry status
retry chain gym_metasploitable_ms2_distcc_exec --var target=172.17.0.2
retry chain gym_metasploitable_ms2_distcc_exec --sudo   # guarded: prints a warning, waits for YES
# distill a finished loop trace into a reusable chain:
chain_distill t0001 --write
# choose what the loop may run (837 shell verbs + every lazyaddon):
verb list addon
verb on addon:adcs_attacks
gym_ms2 list
gym_ms2 validate
lazy_addon update --all --dry-run
```

`lab start metasploitable` prints the container IP and the `assign rhost`
line, starts Apache when the image boots without it, and applies the gym
migrations automatically (`modules/metasploitable_migrations.py`): core
daemons, telnet/rlogin/rsh access from the docker subnet, anonymous FTP,
an open X display, the Shellshock CGI, the mutillidae database (setup +
mirror into `metasploit`) and the canonical DVWA DOM XSS page. Three
vectors need extra cheerleading inside a container, and migrations fix
them too: a Python DNS responder stands in for `bind9` (Docker strips the
`capset` it wants), a userspace `rpc.mountd` stands in for the kernel
NFS server, and `/root/.rhosts` trusts the loopback for `rsh`. All 45
shipped vectors yield a shell on the lab. Setup guide:
[`docs/gym-setup.md`](docs/gym-setup.md).

The outcome bus updates the world model, kill-chain, intel graph, attack
graph, C2 banners/CVEs/notes, objectives and session report from one
event. Contracts: [`docs/autonomous-loop.md`](docs/autonomous-loop.md),
[`docs/outcome-bus.md`](docs/outcome-bus.md),
[`docs/emulation-runner.md`](docs/emulation-runner.md),
[`docs/metasploitable-gym.md`](docs/metasploitable-gym.md).

Then, inside the `(LazyOwn) >` shell:

```text
doctor          # preflight: verifies Python, venv, packages, certs, SecLists, tools
wizard          # guided config (auto-detects lhost, walks 8 steps incl. LLM provider)
ping            # confirm the target is up and detect its OS
lazynmap        # full port + service scan
```

If `doctor` reports a blocking failure (red), fix it before going further   it
tells you the exact `pip install` / `apt install` command for whatever is
missing. Warnings (yellow) are optional features you can ignore for now.

## Autonomous loop

LazyOwn ships a native autonomous loop: one command drives a full
engagement round by round (scope, enrichment, planning, workers, guard,
traffic, findings, retest, compaction, intel fusion, report), with every
step persisted and auditable under `sessions/lazy/`.

```text
auto_loop --target 10.10.10.5 --rounds 6 --workers 2 "gain initial access"
lazy_loop --view            # resume/observe with the live worker monitor
lazy_view t0001             # attach the monitor from another terminal
lazy_orchestrator           # admin console: stages, verbs, playbooks, gyms, chains, profiles, LLM chain, guard
```

Highlights:

- configurable pipeline: enable/disable each stage and manage the auto
  verb registry (`lazy_orchestrator` Pipeline and Verbs tabs, with a
  searchable command picker when adding verbs);
- playbook administration: list, preview, create, edit and delete
  `playbooks/*.yaml` from the `lazy_orchestrator` Playbooks tab;
- gym administration: YAML definitions under `gyms/`, persistent runs in
  the world model, and a `lazy_orchestrator` Gyms tab to start/stop them;
- transparent execution: every step is narrated live, with heartbeats, a
  stall watchdog and thread-stack dumps when nothing moves;
- safe teardown: `Ctrl+C`, `qa`, `exit`, EOF and `atexit` kill children,
  close shell sessions, pause tasks and leave everything resumable;
- intel fusion: each round merges logs into the world model, findings
  lifecycle and objectives via `lazy_bridge.sync_all`.

Full documentation: [`docs/autonomous-loop.md`](docs/autonomous-loop.md).

# Core Architecture
LazyOwn is built around a modular, command-driven architecture that provides flexibility and extensibility for security testing workflows.

# LazyOwn Skills   MCP Integration

Connect AI agents to the framework via the Model Context Protocol (MCP). The MCP server
(`skills/lazyown_mcp.py`) exposes 838 tools covering the full engagement lifecycle.

```bash
bash scripts/setup_hermes_mcp.sh   # register the MCP server
```

Then restart your agent or run `/reload-mcp`. Full tool playbook: [`skills/lazyown.md`](skills/lazyown.md).
Agent setup details (Claude Code, Hermes, OpenCode, env vars, tool groups): [`docs/mcp-setup.md`](docs/mcp-setup.md).

## Key Features

1. **1101 Attack Commands**: Full kill-chain coverage across Linux, Windows, macOS, and BSD   recon, enum, exploit, privesc, lateral movement, credential access, C2, exfiltration, and reporting.
2. **Interactive cmd2 CLI**: Fuzzy autocomplete, neon-box configurable prompt, command palette (`Ctrl+K`), inline reactive hints after every command, and a Textual TUI dashboard.
3. **Integrated Marketplace**: `yara_marketplace` (10 built-in rules: ransomware, C2, webshells, obfuscation, privesc), `nuclei_marketplace` (500+ templates), `marketplace` for community plugins/addons   all browsable via curses TUI.
4. **auto_pwn & hunt**: Autonomous exploitation chaining and threat-informed recon   `auto_pwn` walks kill-chain phases automatically, `hunt` executes targeted discovery based on known TTPs.
5. **Unified Post-Command Tips Engine**: Smart suggestions (kill-chain hints, protips, curiosity, autosuggest) with ELO rating, badges (First Blood, Arsenal Master, Kill Chain Master), and VRI rewards   gamified operator experience.
6. **Automatic Session Crypto**: `auto_crypto` encrypts sensitive session files on exit and decrypts on startup (PBKDF2HMAC-SHA256 600k iterations + Fernet, cross-process flock). Honest threat model: this is **cold-disk-at-rest** protection — the key material lives in the engagement directory (`sessions/.state_secret`, 0600, owner-tightened automatically), so it defeats disk seizure without `sessions/` and local-disk attackers only when combined with `LAZYOWN_MASTER_PASSWORD` for portable sealing; a live compromised teamserver keeps plaintext while running, and the outcome ledger scrubs secrets at the source (`core.text.redact_command_line`).
7. **AI-Native Architecture**: MoE (Mixture of Experts) router, RL training, SWAN orchestrator, Hive Mind multi-agent system, ACI (Autonomous Campaign Intelligence) planner   a C2 that plans, executes, and learns autonomously.
8. **Multi-Stage Obfuscated Go Implants**: Two-stage beacon delivery with SHA-256-pinned stage integrity (mismatch fails closed), TLS 1.2 floor, compile-time VM/sandbox/debugger evasion, polymorphism, and LOLBAS-based stagers. Staging transport is WinHTTP; the C2 wire itself is AES-encrypted and HMAC-signed (implant) / AES-256-CFB + HMAC (BlackSandBeacon Linux). Tested on Kernel 6.12 and Windows 10.0.20348.
9. **Linux BOF (Beacon Object Files)**: Open-source C2 framework with BOF support for Linux via ELF `dlopen` runtime. Source-compatible `datap` API with Windows BOF contract. Direct syscalls and `io_uring` support.
10. **Decoy Blue Team Trap**: Flask decoy website records video/audio and captures images of unauthorized visitors (blue team operators probing the C2), stored in `sessions/captured_images`.
11. **Bloodhound Attack Surface**: Upload Bloodhound ZIP data to render interactive attack surface graphs with filtering and search, augmented by `lazynmap` discovery data.
12. **AI-Powered Phishing Engine**: Groq/DeepSeek AI-generated email templates with dynamic URL generation, tracking pixels, URL shortening, and test endpoint creation.

**Capability honesty.** Every offensive capability is tracked as native, catalogue, spec or external in [`docs/capability-matrix.md`](docs/capability-matrix.md), with its implementation and test. In-memory staging is diskless execution, not invisibility: the payload never lands on disk, but the process, memory and network behaviour stay observable (the staging doctrine lives in `external/.exploit/blacksandbeacon/docs/STAGING.md`).

---

3. **Decoy**: if the ip addres not match with 127.0.0.1 or lhost flask will show a decoy website this decoy site will record a video with audio and take pictures from the intruder (sessions/captured_images) like a small versión of storm breaker to know who is the blueteam operator

![image](https://github.com/user-attachments/assets/17f36120-3a17-4ee3-9358-8f4f6caa07bf)


4. **Adversary Simulation**: Advanced capabilities for generating red team operation sessions, ensuring meticulous and effective simulations.

<img width="1876" height="904" alt="image" src="https://github.com/user-attachments/assets/21fce6cc-9a99-486a-8ac6-702bece3a21b" />


5. **Task Scheduling**: Utilize the `cron` command to schedule and automate tasks, enabling persistent threat simulations.
6. **Real-Time Results**: Obtain immediate feedback and results from security assessments, ensuring timely and accurate insights.
7. **RAT and Botnet Capabilities**: Includes features for remote access and control, allowing for the management of botnets and persistent threats.
8. **C2 Framework IA Powered**: Acts as a command and control (C2) framework, enabling covert communication and control over compromised systems. and many IA bots to improve your opsec, Developed in Flask, providing a user-friendly interface for seamless interaction. Now with network discovery capabilities, allowing us to see the attack surface on our client map clearly and intuitively with filters and a search panel. New functionalities are coming soon.
![image](https://github.com/user-attachments/assets/f0b61d32-a67d-4036-809e-1d6f5e872057)


- **C2 LazyAddon Creator**: Guided `/addons` pages in the C2 dashboard to author `lazyaddons/*.yaml` integrations without touching YAML by hand. One form exposes every addon option (name, description, author, version, enabled, target OS, trigger services, category, module type, install type, parameters, tool block, C2 extras, environment variables) with tooltips, placeholders, and per-field help. Placeholder chips (`{rhost}`, `{url}`, declared params, and every payload.json key) are drag-and-drop into command boxes. Server-side validation rejects unsafe names, path traversal, unknown placeholders, and malformed URLs before the file is written; writes are atomic and secure (temp file created with restrictive permissions via `mkstemp` + `fchmod`, flushed and fsynced, then promoted with `os.replace`). The list and YAML preview pages complete the lifecycle. Every mutating route is CSRF-protected. Contract: `lazyc2/addon_creator.py` + `lazyc2/blueprints/addons.py`, covered by `tests/test_addon_creator.py` and the `tests/run_mutation_addon_creator.py` mutation gate.


9. **Obfuscated and Malleable GO Implants**: The command with the payload comes obfuscated by default. Instead of directly downloading the beacon, it downloads a stub created in C to download the beacon, which is XOR-encoded with a key. It is then decoded in memory and executed in a temporary path with a unique name to evade detection, using svchost in Windows and lazyservice in Linux. This performs a two-stage implant, which has been tested on Kernel 6.12 and Windows [Version 10.0.20348.3807]. Additionally, an alternative Windows stub using LOLBAS PS1 and Csharp has been added, along with a version of ebird3 in LOLBAS that uses the same technologies. The Go beacon is a multi-platform, highly obfuscated implant tailored for advanced red teaming operations. It features polymorphism, operates in a configurable stealth mode, and secures communications with AES-256 encrypted channels. The beacon blends into environments by simulating legitimate network traffic and evades detection by identifying virtual machines, sandboxes, containers, and debuggers, dynamically adjusting its behavior. With a minimal footprint, it supports robust network discovery through ping-based host enumeration and port scanning of configured targets. The implant excels at exfiltrating sensitive data, including private keys, AWS credentials, browser credentials, and system logs. It offers dynamic TCP proxying for traffic redirection, privilege escalation attempts, and system log cleaning. Persistence is achieved across Windows, Linux, and macOS via scheduled tasks, systemd, crontab, and LaunchAgents. Additional capabilities include adversary emulation (MITRE ATT&CK), file timestamp obfuscation, and directory compression for exfiltration. Built with Go vet for code health, the implant integrates seamlessly with Dockerized environments and AWS Firecracker microVMs, making it a cornerstone of modern red team infrastructure, Built with Go vet for code integrity, the implant leverages Cloudflare for traffic obfuscation, routing communications through secure, high-performance redirectors to conceal C2 infrastructure. The Go binary is hardened with Garble obfuscation, thwarting reverse engineering and signature-based detection. On Windows, the implant employs extension camouflage to masquerade as benign files (e.g., `.pdfx`) and embeds custom icons via `rsrc` for convincing social engineering.

![image](https://github.com/user-attachments/assets/4e114c5c-d28d-4570-9e02-6868bb838dd2)

## **Available beacon commands**:
 - **stealth_off** stop being stealthy, Disables stealth mode, allowing normal operations.
 - **stealth_on** enter ninja mode, Enables stealth mode, minimizing activity to avoid detection.
 - **download:** download:[filename] Downloads a file from the C2 to the compromised host.
 - **upload:** [filename]: Uploads a file from the compromised host to the C2.
 - **rev:** Establishes a reverse shell to the C2 using the configured port.
 - **exfil:** Exfiltrates sensitive data (e.g., SSH keys, AWS credentials, command histories).
 - **download_exec:** download_exec:[url]: Downloads and executes a binary from a URL (Linux only, stored in /dev/shm).
 - **obfuscate:** [filename]: Obfuscates file timestamps to hinder forensic analysis.
 - **cleanlogs:** Clears system logs (e.g., /var/log/syslog on Linux, event logs on Windows).
 - **discover:** Performs network discovery, identifying live hosts via ping.
 - **adversary:**[id_atomic]: Executes an adversary emulation test (MITRE ATT&CK) using downloaded atomic redteam framework scripts.
 - **softenum:** Enumerates useful software on the host (e.g., docker, nc, python).
 - **netconfig:** Captures and exfiltrates network configuration (e.g., ipconfig on Windows, ifconfig on Linux).
 - **escalatelin:** Attempts privilege escalation on Linux (e.g., via sudo -n or SUID binaries).
 - **proxy:**[listenip]:[listenport]:[targetip]:[targetport] Starts a TCP proxy redirecting traffic from listenAddr to targetAddr.
 - **stop_proxy:**[listenaddr] Stops a TCP proxy on the specified address.
 - **portscan:** Scans ports on discovered hosts and the configured rhost.
 - **compressdir:**[directory]: Compresses a directory into a .tar.gz file and exfiltrates it.
 - **sandbox:** Get info about the system if it's a sandbox or not.
 - **isvm:** Get info about the system if it's a virtual machine or not.
 - **debug:** Get info about the system if the target is debugged or not.
 - **persist:** Try to persist mechanism in the target system.

---

## Command Capabilities

LazyOwn provides 1101 commands across 13 kill-chain phases, available from both CLI and web C2 dashboard:

| Phase | Highlight Commands |
|-------|-------------------|
| Recon | `lazynmap`, `ping`, `whatweb`, `gobuster`, `ffuf`, `dig`, `dnsenum`, `finalrecon` |
| Enum | `enum4linux`, `cme`, `bloodhound`, `nuclei`, `kerbrute`, `ldapdomaindump` |
| Exploit | `auto_pwn`, `hunt`, `ss` (searchsploit), `venom`, `lazymsfvenom`, `searchhash` |
| Post-Exploit | `linpeas`, `winpeas`, `blacksandbeacon`, `mimikatzpy`, `disableav` |
| Persistence | `persist`, `backdoor`, `cron`, `schtask`, `createwebshell` |
| PrivEsc | `getcap`, `sudo`, `adcs_check`, `privesc_predictor` |
| Cred Access | `secretsdump`, `evil`, `getnpusers`, `hashcat`, `john`, `spraykatz` |
| Lateral | `psexec`, `wmiexec`, `ssh_cmd`, `chisel`, `ligolo`, `bloodhound` |
| Exfil | `exfil`, `upload_gofile`, `encrypt`/`decrypt`, `compressdir` |
| C2 | `lazyc2`, `blacksandbeacon`, `createrevshell`, `listener_go` |
| Reporting | `report`, `lazyreport`, `campaign_sitrep`, `timeline`, `dashboard` |
| AI/Agents | `auto_loop`, `recommend_next`, `playbook_generate`, `playbook_run`, `orchestrate` |
| Marketplace | `yara_marketplace`, `nuclei_marketplace`, `marketplace`, `lab` |

Core management: `assign`, `show`, `doctor`, `wizard`, `scope`, `collab_join`, `config_banner`, `palette`, `fz`.

See [`COMMANDS.md`](COMMANDS.md) for the full 1101-command reference and [`ESSENTIALS.md`](ESSENTIALS.md) for the 18 commands that cover 80% of engagements.

## Go deeper

| Guide | Contents |
|-------|----------|
| [`docs/collaboration.md`](docs/collaboration.md) | Multi-operator C2: SSE stream, publish, target locks |
| [`docs/covert-channels.md`](docs/covert-channels.md) | Covert C2 transports: DoH beacon, DGA domain rotation, malleable HTTP/TLS profiles, cloud exfil, detection surface |
| [`docs/deception.md`](docs/deception.md) | Deception layers: masquerade proxy and fake-stack profiles, decoy API, tarpit maze, honeytokens, behavioral banner check, alert escalation |
| [`docs/autonomous-loop.md`](docs/autonomous-loop.md) | Autonomous loop: pipeline stages, auto verbs, observability, audit, teardown, retry/resume, chain distillation, verb catalog, multi-target `auto_pwn`, C2 credential fallback |
| [`docs/command_chain.md`](docs/command_chain.md) | `prev`/`next`: what runs before and after a verb |
| [`docs/os-inference.md`](docs/os-inference.md) | Live OS inference: TTL probe, banner fallback, world-model `os_hint`, verb compatibility, profiling merge |
| [`docs/auto-nuclei.md`](docs/auto-nuclei.md) | Context-ranked Nuclei sweep: evidence tokens, bounded template selection, outcome-bus findings |
| [`docs/metasploitable-gym.md`](docs/metasploitable-gym.md) | Gym: 46 indexed MS2 vectors, migrations, verified matrix |
| [`docs/lazymode.md`](docs/lazymode.md) | lazymode (code mode): the `lazy` SDK facade, hybrid Python/Lua runners, the two MCP tools, and the per-vector exploit playbooks |
| [`docs/lab-gym-toolkit.md`](docs/lab-gym-toolkit.md) | AD Docker gym, self-healing WinBox gym, gym auto-chain, lab scope guard, lazycreds KB, lazyoob canary, web playbook, kerninc addon |
| [`docs/windows-handoff.md`](docs/windows-handoff.md) | Windows foothold handoff: CompressLoader/beacon chains, Cacti http2shell, WHvP hyperloader, webshell sessions |
| [`docs/beacon-mutation.md`](docs/beacon-mutation.md) | Sandboxed beacon mutation recipes, EDR oracle, handoff fallback, Blister driver/BOF sequence |
| [`docs/whitewraith-edr-lab.md`](docs/whitewraith-edr-lab.md) | WhiteWraith compile-on-victim profiles and live Linux EDR Docker gym evaluation |
| [`bofs/README.md`](bofs/README.md) | BOF catalog and delivery: Linux/Windows desktop capture with view-only RFB VNC, probofs Windows suite, Blister loader, staging flow |
| [`docs/browser-sync.md`](docs/browser-sync.md) | Real browser session into the proxy: cookie extension, receiver, identity injection, Match and Replace rules |
| [`docs/mcp-setup.md`](docs/mcp-setup.md) | MCP setup per agent, env vars, 153 tool groups |
| [`docs/cli-ux.md`](docs/cli-ux.md) | Audit mode, fuzzy autocomplete, prompt themes, palette, dashboard |
| [`docs/ai-architecture.md`](docs/ai-architecture.md) | MoE router, RL trainer, SWAN, Hive Mind, detection oracle |
| [`docs/operator-safeguards.md`](docs/operator-safeguards.md) | Scope guard, reproducible installs |
| [`docs/profiles.md`](docs/profiles.md) | Install profiles: `full` vs `light` (`LAZYOWN_PROFILE`) |
| [`docs/lua-plugins.md`](docs/lua-plugins.md) | Write Lua plugins for the shell |
| [`docs/lazyaddons-yaml.md`](docs/lazyaddons-yaml.md) | Author YAML tool integrations: native `{argN}` arguments, addon defaults, command catalog |
| [`docs/telegram-bot.md`](docs/telegram-bot.md) | Telegram Hermes C2 bot setup |
| [`docs/beacons-linux-bof.md`](docs/beacons-linux-bof.md) | Linux BOF beacon: build, deliver, port from Windows |
| [`docs/emulation-runner.md`](docs/emulation-runner.md) | Atomic emulation runner: single resolve-render-run contract, `atomic_exploit` package decomposition, APT walkthrough |
| [`edrs/README.md`](edrs/README.md) | EDR catalogue: Windows and Linux Docker gym profiles, manager container, silent install/status/uninstall, WhiteWraith evaluation |
| [`lazygui/README.md`](lazygui/README.md) | PySide6 teamserver console: backend endpoints, topology graph, themes, animations, toast notifications, resilience tests |
| [`docs/quality_gates.md`](docs/quality_gates.md) | Quality gates: mypy/bandit zero, docker-parity loop, mutation sandbox, freeze metric; baselines in `scripts/baselines/README.md` |
| [`docs/related-projects.md`](docs/related-projects.md) | Related beacons, C2s, and tooling |

## Full references (auto-generated, standalone)

- [`COMMANDS.md`](COMMANDS.md)   full 1101-command reference
- [`UTILS.md`](UTILS.md)   helper-function reference for `utils.py`
- [`CHANGELOG.md`](CHANGELOG.md)   release history

## Media

![LazyOwn golden path demo](assets/demo/golden-path.gif)

- YouTube, podcast, and DeepWiki links live with the launch kit: [`docs/launch_kit/POSTS.md`](docs/launch_kit/POSTS.md)

## Detection kit

Ready-made defensive indicators for the beacon and C2 wire surface: 6 Sigma
rules, 6 Suricata rules and a MISP event import in
[`detection_kit/`](detection_kit/README.md) (`python detection_kit/build_kit.py <version>`
packs a release tarball). Plus the shipped [`yara_rules/`](yara_rules/) corpus and
SARIF code-scanning output via `readmenator . --sarif`.

## License

LazyOwn is free software under the GNU Affero General Public License v3 (AGPL-3.0)   see [`LICENSE`](LICENSE). Comes with ABSOLUTELY NO WARRANTY.

## Acknowledgments

### Thanks to pwntomate

An excellent tool that I adapted a bit to work with the project; all credits go to its author honze-net Andreas Hontzia. Visit and show love to the project: <https://github.com/honze-net/pwntomate>

### Thanks to Sicat

An excellent tool for CVE detection, I implemented only the keyword search as I had to change some libraries. Soon also for XML generated by nmap :) Total thanks to justakazh. <https://github.com/justakazh/sicat/>

### Thanks to josefcohernandez

For identifying and reporting the Docker build failures caused by the repo.charm.sh outage and the Python version incompatibility. His report led to the fixes in `lazyown-docker/Dockerfile`.

### Thanks to EQSTLab (via yym8538)

For two critical security advisories that helped us harden the framework and fix serious vulnerabilities. Their responsible disclosure makes LazyOwn safer for the entire community.

## Hacktricks

Honestly, the team is speechless, and I think I speak for everyone when I say that when I started, I was reading everything on Hacktricks, and now being on one of their pages fills us with love. Thank you so much, Hacktricks, for your amazing work!
[https://hacktricks.wiki/en/linux-hardening/post-exploitation/linux-fileless-execution.html](https://hacktricks.wiki/en/linux-hardening/post-exploitation/linux-fileless-execution.html)

### KitPloit.com

We, the people who dedicate time to LazyOwn, are flattered by that excellent review on [Kitploit](https://x.com/KitPloit/status/2105568661779907031). Thank you so much, it helps us reach a wider community.

- [https://kitploit.com/es/tools/github/grisuno/lazyown](https://kitploit.com/es/tools/github/grisuno/lazyown)
- [https://kitploit.com/en/tools/github/grisuno/blacksandbeacon](https://kitploit.com/en/tools/github/grisuno/blacksandbeacon)
- [kitploit.com/en/tools/github/grisuno/cve-2022-22077](kitploit.com/en/tools/github/grisuno/cve-2022-22077)
- [https://kitploit.com/es/tools/github/grisuno/beacon](https://kitploit.com/es/tools/github/grisuno/beacon)
- [https://kitploit.com/es/tools/github/grisuno/estorides](https://kitploit.com/es/tools/github/grisuno/estorides)
- [https://kitploit.com/es/tools/github/grisuno/quantumvault](https://kitploit.com/es/tools/github/grisuno/quantumvault)

### Spook.news

Thank you so much, Spooky News members! It's an honor to be recommended by you. Thank you so much!
[https://spook.news/members/stipko_news_pv.php?id=65519](https://spook.news/members/stipko_news_pv.php?id=65519)

### Rettercorp.com

Thank you very much for highlighting our work; we are very proud that you do so from the heart.
[https://www.rettercorp.com/en/exploit/grisuno-blacksandbeacon](https://www.rettercorp.com/en/exploit/grisuno-blacksandbeacon)

### offensive.agency
offensive.agency your diagrams are fantastic, truly excellent. Thank you so much for showcasing our work on a larger stage.
[https://www.offensive.agency/agent/lazyown](https://www.offensive.agency/agent/lazyown)

### intel.cybersecurityit.com.br

intel.cybersecurityit.com.br It’s great to have support from Brazil! We are grateful for your Sigma, Yara, and Suricata rules (and more). I’m sure the blueteam folks appreciate them just as much as we do. Thank you very much!
[https://intel.cybersecurityit.com.br/#/detection/frameworks/lazyown](https://intel.cybersecurityit.com.br/#/detection/frameworks/lazyown)

### Vulners.com

Thank you so much, Vulners! All publicity is good publicity, and we will strive to improve.
[https://vulners.com/kitploit/KITPLOIT:TOOLS-GITHUB-GRISUNO-LAZYOWN](https://vulners.com/kitploit/KITPLOIT:TOOLS-GITHUB-GRISUNO-LAZYOWN)

### Bharat Kayth

We love your post bro :D Thank you so much.
[https://www.linkedin.com/posts/splog_lazyown-is-a-comprehensive-red-team-framework-share-7445191628039974912-viWM/](https://www.linkedin.com/posts/splog_lazyown-is-a-comprehensive-red-team-framework-share-7445191628039974912-viWM/)

### cmd2

Thanks to cmd2 for making this tool possible through their great work, and we love being recommended as a good example of tools made with cmd2, we are honored.
[https://pypi.org/project/cmd2/](https://pypi.org/project/cmd2/)

## ZONE.CI 全球网

Many thanks to [ZONE.CI](https://zone.ci/secarticles/wx/587776.html) for their review, but they failed to check some repositories before confirming that we're missing capabilities announced in the readme. They're not in the repo, but they load as lazy add-ons ;) [blacksandbeacon](https://github.com/grisuno/blacksandbeacon) event [kiploit](https://kitploit.com/en/tools/github/grisuno/blacksandbeacon) known  [win beacon](https://github.com/grisuno/beacon)

CN-Sec/ZONE.CI was wrong to say that these techniques "were not implemented." Hacktricks ([https://hacktricks.wiki/en/linux-hardening/post-exploitation/linux-fileless-execution.html](https://hacktricks.wiki/en/linux-hardening/post-exploitation/linux-fileless-execution.html)
), one of the most respected sources in offensive security, includes LazyOwn as an official reference for:
- Fileless post-exploitation techniques in Linux <!-- claim-ok: Hacktricks category name, not a LazyOwn claim -->
- Linux BOF implementation with .so/dlopen
- Memory staging (runtime decoding/decompression)
- Deleted-file execution

[https://zone.ci/secarticles/wx/587776.html](https://zone.ci/secarticles/wx/587776.html?utm_source=lazyown_redteam)

## mcpharbor.app

Many thanks to mcpharbor.app for adding the lazyown mcp to their list of tools; we are honored to be featured on their website.
[https://mcpharbor.app/tools/grisuno-lazyown/](https://mcpharbor.app/tools/grisuno-lazyown/?utm_source=lazyown_redteam)

## Verified Skill

We are proud that our humble skill has been verified in verified skills, it gives us a lot of encouragement to continue developing this lovely community.
[https://verified-skill.com/skills/grisuno/lazyown/lazyown?utm_source=lazyown_redteam](https://verified-skill.com/skills/grisuno/lazyown/lazyown?utm_source=lazyown_redteam)

## CN-Sec

Some echoes of Zone.ci, in any case we appreciate their words, they were not in vain and we have not only mitigated a large part of what was mentioned, if not all, and we will continue to improve day by day.
[https://cn-sec.com/archives/5401000.html](https://cn-sec.com/archives/5401000.html)

## Awesome bof

Thank you so much for your work compiling bofs, it's incredible! We are proud to be indexed in your magnificent list
[https://chryzsh.github.io/awesome-bof/site/](https://chryzsh.github.io/awesome-bof/site/)

## LibHunt

Great comparison! We love that the community does these benchmarks so that at the end of the day each operator can choose the best option. Thank you very much, LibHunt.
[https://www.libhunt.com/compare-LazyOwn-vs-tor-rootkit](https://www.libhunt.com/compare-LazyOwn-vs-tor-rootkit)



## Star History

<a href="https://www.star-history.com/#grisuno/LazyOwn&Date">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=grisuno/LazyOwn&type=Date&theme=dark" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=grisuno/LazyOwn&type=Date" />
   <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=grisuno/LazyOwn&type=Date" />
 </picture>
</a>
<!-- deploynator-footer -->

---

Deployed with [deploynator](https://github.com/grisuno/deploynator)

<!-- /deploynator-footer -->

<!-- readmenator-kb-link -->
## Knowledge Base

This project has been analyzed by [ReadMenator](https://github.com/grisuno/ReadMenator),
a zero-token polyglot static analysis tool. Regenerate with
`pip install readmenator && readmenator . --rebuild`. Analysis outputs:

- **[KNOWLEDGE_BASE.md](./KNOWLEDGE_BASE.md)** -- Full architecture reference with all
  classes, functions, imports, dependency graphs, UML class diagrams, security
  audit findings, community analysis, taint paths, hotspots, cycles, and more.
- **[readmenator-agent/](./readmenator-agent/)** -- Agent-friendly, grep-optimized index.
  - `INDEX.md` -- Quick reference: what each file does
  - `SYMBOLS.md` -- Every symbol with file:line
  - `ARCHITECTURE.md` -- Internal dependency pairs + external imports
  - `API.md` -- Public function contracts
  - `GOTCHAS.md` -- Change warnings (blast radius, cycles, hotspots)
  - `SECURITY.md` -- Findings by severity with fix hints
  - `MEMORY.md` -- Rules, workflow, style, deliverables, session log
  - `MANIFEST.json` -- Freshness (git_commit + source_fingerprint) + read order
  - `KB_<subsystem>.md` -- Per-subsystem context
  - `recipes/*.md` -- Grounded task guides (add-function, fix-cycle, ...)
- **[readmenator-wiki/](./readmenator-wiki/)** -- Navigable wiki (start here for the big picture).
  - `index.md` -- Entry point: overview, reading order, god nodes, connections
  - `community_*.md` -- One synthesis page per code community
  - `connections.json` -- Typed bridges between communities
  - `queries.md` -- Suggested questions + answer log
  - `REPORT.md` -- Honest audit: coverage, confidence, limits
- **[readmenator-graphrag/](./readmenator-graphrag/)** -- Zero-token GraphRAG index.
  - `index.json` + `REPORTS.md` -- Query with `readmenator . ask "<question>"`
- **[readmenator-apidocs/](./readmenator-apidocs/)** -- API reference (Sphinx/Doxygen style).
  - `index.md` + `modules/*.md` -- Signatures, parameters, returns, raises, examples, call graphs
  - `architecture.md` -- Tiered architecture + execution flows (control flow, call tree, sequence)
  - `classes.md`, `genindex.md`, `COVERAGE.md` -- Hierarchy, A-Z index, doc coverage + warnings
  - `index.html` + `api/` -- Offline searchable browser and machine-readable model (`api/index.json`, `api/modules/*.jsonl` one entity per line)
- **[readmenator-maps/](./readmenator-maps/)** -- Interactive gallery (`index.html`).
  - 5 system maps: architecture, workflow, sequence, dataflow, lifecycle
  - `graph-force.html` -- Force-graph explorer (2D/3D, reach, paths, lenses)
  - `graph-bundle.html` -- Edge bundle explorer (circle + sphere)
  - `components.html` -- Component diagrams
- **[docs/](./docs/)** -- Static site (GitHub Pages ready).
  - Gallery copy + `llms.txt` (agent entry point) + `md/` docs + video
- **[readmenator-diagrams/](./readmenator-diagrams/)** -- Component diagrams.
  - `analysis.json` + `graph LR` markdown + per-component pages + `index.html`
- **[readmenator-rules/](./readmenator-rules/)** -- Suggested Semgrep rules (`*.yml`),
  `yara_rules.yar` (YARA-lite) + `exclusions.yaml` (false-positive blocklist)
- **[readmenator.mp4](./readmenator.mp4)** -- Cinematic synthwave overview video
- **[.cursorrules](./.cursorrules)** -- Generated AI assistant rules
- **`readmenator_audit.sarif`** -- SARIF v2.1.0 audit (written when the security scan is on)

Cache (`.readmenator_cache/`), packaged agent skills (`.claude/skills/`), and the
GitHub wiki mirror are also produced on `run`/`--rebuild`.

AI agents: Read `readmenator-wiki/index.md` first for the big picture, then `readmenator-agent/INDEX.md` for grep-friendly lookup.
Developers: Read `KNOWLEDGE_BASE.md` for full architecture reference, open `readmenator-maps/index.html` for the visual gallery.
<!-- /readmenator-kb-link -->

<!-- testme-footer -->

---

Tested with [TestMe](https://github.com/grisuno/testme)

<!-- /testme-footer -->
