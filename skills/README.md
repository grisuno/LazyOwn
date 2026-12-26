# LazyOwn Skills — MCP Integration

Connect Claude Code (and Claude web) to the full LazyOwn framework via the
Model Context Protocol. The MCP server exposes 154 tools covering the full
engagement lifecycle: recon, exploitation, C2, autonomous loops, knowledge
bases, multi-agent orchestration, and campaign reporting.

Register once and all `lazyown_*` tools become available to Claude:

```bash
claude mcp add lazyown python3 /home/grisuno/LazyOwn/skills/lazyown_mcp.py
```

After registration, restart with `bash skills/mcp_restart.sh` whenever
`lazyown_mcp.py` or an imported module changes.

## Files

| File | Purpose |
|------|---------|
| `lazyown_mcp.py` | MCP server — exposes 154 LazyOwn tools to Claude and Hermes |
| `lazyown.md` | Claude Code skill / slash-command documentation |
| `lazyown/` | Hermes Agent skill definition (SKILL.md with frontmatter) |
| `lazyaddon-creator/` | Skill definition for one-shot `lazyaddons/*.yaml` authoring from a GitHub URL |
| `bof-creator/` | Skill definition for one-shot BOF authoring from a GitHub URL or an idea (`/bof-creator`): CRT-less C for Windows COFF (mingw) and Linux ELF (gcc `-nostdlib`), loader contracts, compile/verify checks, `bofs/<name>.yaml` |
| `apt-emulation/` | Skill definition for end-to-end APT emulation (`/apt-emulation`): research, resolve, plan, stage, emulate, shell, clean |
| `atomic-exploit/` | Skill definition for YAML-administered exploits (`/atomic-exploit`): one file per exploit, no Python changes |
| `c2-session/` | Skill definition for live malleable C2 sessions (`/c2-session`): server lifecycle, deploy, exec, loot, key discipline |
| `loop-llm/` | Skill definition for one-shot loop-mode LLM legs (`/loop-llm`): pool contract, factory prefix, priorities |
| `marketplace-contributor/` | Skill definition for one-shot marketplace contributions from a GitHub URL: YARA rules (`yara_rules/`), Nuclei wrappers (`lazyaddons/` + `tools/*.tool`), pwntomate tools |
| `awesome-windows-security/` | Skill definition for the Windows offensive router (`/awesome-windows-security`): ATT&CK classification from the awesome-windows-security catalogue, legacy-ID normalisation, MITRE-to-Atomic GUID translation, artefact generation, in-scope execution, `apt_chain` and the autonomous loop |
| `lazyown_policy.py` | Reward-based policy engine for the auto_loop; detection-aware reward shaping |
| `lazyown_facts.py` | Structured fact extraction from nmap XML and tool output |
| `lazyown_objective.py` | Objective queue + soul.md management |
| `lazyown_llm.py` | LLM bridge: Groq native tool-call + Ollama ReAct |
| `lazyown_automapper.py` | Auto-discovery of addons/tools/plugins as dynamic MCP tools |
| `lazyown_parquet_db.py` | Parquet knowledge base: session history + GTFOBins + LOLBas + ATT&CK |
| `lazyown_campaign.py` | Campaign store: episode reflection + lesson extraction |
| `autonomous_daemon.py` | 4-role asyncio daemon: objective loop, execution engine, world model watcher, drone coordinator |
| `hive_mind.py` | Queen (Claude) + Drone (Groq/Ollama) multi-agent system with LazyHebb memory |
| `swan_agent.py` | SWAN orchestrator: MoE routing + RL Q-learning + ensemble synthesis + detection oracle feedback |
| `mcp_restart.sh` | Restart helper for the MCP server process |

---

## Quick Start

### 1. Register the MCP server in Claude Code

```bash
bash scripts/setup_hermes_mcp.sh
```

Or copy `.mcp.example.json` to `.mcp.json` and set `LAZYOWN_DIR` to the absolute
path of this checkout:

```json
{
  "mcpServers": {
    "lazyown": {
      "command": "python3",
      "args": ["${LAZYOWN_DIR}/skills/lazyown_mcp.py"],
      "env": {
        "LAZYOWN_DIR": "${LAZYOWN_DIR}"
      }
    }
  }
}
```

### 2. Register the MCP server in Hermes Agent

```bash
bash scripts/setup_hermes_mcp.sh
```

Or manually from the repository root:

```bash
hermes mcp add lazyown python3 skills/lazyown_mcp.py
```

Then restart Hermes or run `/reload-mcp`.

### 3. Install the slash command (optional — Claude Code only)

```bash
cp skills/lazyown.md ~/.claude/commands/lazyown.md
```

### 4. Use from Claude Code

After restarting Claude Code, all `lazyown_*` tools are available.
Type `/lazyown` to load the full skill prompt.

```
You: set target to 10.10.11.78 and start the autonomous loop
Claude: [calls lazyown_set_config → lazyown_auto_loop]
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `LAZYOWN_DIR` | parent of `skills/` | LazyOwn root directory |
| `LAZYOWN_C2_HOST` | `payload.json lhost` | C2 server address |
| `LAZYOWN_C2_PORT` | `payload.json c2_port` | C2 server port |
| `LAZYOWN_C2_USER` | `payload.json c2_user` | C2 username |
| `LAZYOWN_C2_PASS` | `payload.json c2_pass` | C2 password |

---

## All MCP Tools (154)

Tools are grouped by function. All names are prefixed `lazyown_`.

### Core Execution

| Tool | Description |
|------|-------------|
| `run_command` | Execute any LazyOwn shell command (or newline-separated list of commands) |
| `get_config` | Read the current payload.json configuration |
| `set_config` | Write a single key-value pair to payload.json |
| `list_modules` | List all modules and scripts in `modules/` |
| `discover_commands` | Discover all commands available in the LazyOwn shell (builtins, plugins, addons, adversaries) |
| `command_help` | Get full documentation for any LazyOwn command: `help <command>` |

### Target Management

| Tool | Description |
|------|-------------|
| `add_target` | Add or update a target in payload.json's `targets` list |
| `list_targets` | List all targets with IP, domain, ports, status, tags, and notes |
| `set_active_target` | Set a target from the list as active — updates `rhost`, `domain`, and related fields |

### C2 / Implant Control

| Tool | Description |
|------|-------------|
| `c2_command` | Task a beacon connected to the LazyOwn C2 server |
| `c2_status` | C2 health check + dashboard data |
| `get_beacons` | List connected beacons/implants |
| `run_api` | Execute a shell command on the C2 host via `/api/run` REST endpoint |
| `c2_profile` | Show, set, or list malleable C2 profiles (sleep, jitter, HTTP headers, URI paths) |
| `c2_vuln_analysis` | Ask the C2 AI (Groq) to analyse a vulnerability or CVE |
| `c2_redop` | Ask the C2 AI (Groq) to plan a red team operation |
| `c2_search_agent` | Delegate a research query to the C2 AI search agent (OSINT, technique lookup) |
| `c2_script` | Ask the C2 AI (Groq) to generate an exploit or pentest script |
| `c2_adversary` | Emulate a MITRE ATT&CK adversary or technique via the C2 AI |

### Session Awareness (C2 Implant State)

| Tool | Description |
|------|-------------|
| `session_status` | Live C2 implant view: OS/user/hostname/IPs, privileged vs unprivileged, discovered hosts, campaign tasks. Reads `sessions/{client_id}.log` CSVs directly — no lazyc2.py dependency |
| `list_sessions` | Browse files in `sessions/` directory |
| `read_session_file` | Read any file in `sessions/` |
| `session_state` | Aggregated session state: phase, discovered hosts, ports, credentials, last command |

### Autonomous Loop & Policy

| Tool | Description |
|------|-------------|
| `auto_loop` | Autonomous attack loop: policy recommendation → command resolution → execute → observe → repeat. Supports reactive injection, bridge catalog, LLM fallback, parquet history |
| `policy_status` | Policy engine episode summary: accumulated reward, phase, next-action recommendations per target |
| `recommend_next` | Ask Groq to recommend the best 3-5 next commands ranked by confidence |

### Reactive Intelligence

| Tool | Description |
|------|-------------|
| `reactive_suggest` | Parse raw command output → prioritised reactive decisions. Detects: AV/EDR blocks (evasion via amsi.yaml/darkarmour), privesc hints (SUID/sudo/polkit → adversary_yaml/lazypwn), credentials, new hosts, service versions, shell errors |
| `bridge_suggest` | Query the full LazyOwn command catalog (347 commands, 11 kill-chain phases, MITRE-mapped) for the best command given phase, services, OS, tags. Supports single suggestion, sequence (next 5), list_all, catalog_summary |

### Objectives & Planning

| Tool | Description |
|------|-------------|
| `inject_objective` | Inject a high-level attack objective into the queue. Primary reasoning entry point for the frontier model |
| `next_objective` | Return the full frontier-model context: soul.md + top objective + world state + session facts + timeline |
| `soul` | Read or update `sessions/soul.md` — agent persona, campaign objective, priority order, hard stops |
| `read_prompt` | Read `prompt.md` — full architecture reference for the developer |

### Knowledge Bases

| Tool | Description |
|------|-------------|
| `parquet_query` | Query the Parquet knowledge base: session history, GTFOBins, LOLBas, MITRE ATT&CK techniques. Modes: `session`, `keyword`, `context`, `stats`, `list` |
| `parquet_annotate` | Annotate a session row in `session_knowledge.parquet` with actual outcome after execution |
| `facts_show` | Show structured facts extracted from nmap XML and tool output: open ports, services, credentials, access level. Optionally re-parse sessions/ |
| `cve_search` | Search NVD for CVEs matching product + optional version. Results cached on disk |
| `searchsploit` | Search public exploits by CVE ID or service/version. Uses searchsploit CLI, falls back to ExploitDB API |
| `rag_index` | Incrementally index all sessions/ artefacts into the keyword index. mode: `incremental` (default) or `full`. Returns file/chunk counts |
| `rag_query` | Keyword search over indexed sessions/ artefacts (logs, scans, credentials, XMLs, etc.). Enriches auto_loop thought prompts |
| `threat_model` | Build or load the blue team threat model from session data. Maps commands to MITRE ATT&CK, scores assets by risk, produces IOC registry and Sigma-lite detection rules. Saved to `sessions/reports/threat_model.json` |

### Memory & Learning

| Tool | Description |
|------|-------------|
| `memory_recall` | Query episodic memory for past command executions relevant to a goal |
| `memory_store` | Explicitly save a command execution to episodic memory (auto_loop saves automatically) |
| `eval_quality` | LLM decision quality report: success rate, top/worst MITRE tactics, confidence calibration |

### Campaign & Reporting

| Tool | Description |
|------|-------------|
| `campaign` | Manage a pentest campaign: group targets under a named engagement, CIDR scope, per-host phase tracking, export |
| `campaign_tasks` | CRUD on `sessions/tasks.json` — list/add/update tasks with status workflow: New → Refined → Started → Review → Qa → Done / Blocked |
| `generate_report` | Auto-generate a structured Markdown pentest report from facts, events, credentials, objectives, and timeline |
| `misp_export` | Export session findings as a MISP-compatible event JSON (WorldModel hosts, services, credentials, CVEs) |
| `collab_publish` | Broadcast a structured event to all connected operators via the SSE bus in `modules/collab_bp.py`. Reaches the browser dashboard at `/collab/` and all `curl` SSE subscribers. |
| `timeline` | Generate or return the AI-written red-team timeline narrative (Groq reads all session events → prose summary) |

### Playbooks

| Tool | Description |
|------|-------------|
| `playbook_generate` | Generate a MITRE ATT&CK-grounded playbook from STIX2 technique data and Atomic Red Team tests |
| `playbook_run` | Execute a playbook YAML against the target step by step (dispatches each step as an MCP command) |
| `rea` | Reverse-engineer a local binary, app bundle, .asar or JS/Electron tree via the REA CLI (analyze, inspect-artifact, decompile, search, doctor) |

### Addons, Tools & Plugins

| Tool | Description |
|------|-------------|
| `list_addons` | List all YAML addons in `lazyaddons/`: name, enabled, description, repo URL |
| `list_plugins` | List all Lua plugins in `plugins/`: name, enabled, description |
| `create_addon` | Create a new YAML addon — integrates any GitHub tool into LazyOwn immediately |
| `create_tool` | Create a new pwntomate `.tool` file — applied automatically to matching services on future scans |

### Scheduling & Automation

| Tool | Description |
|------|-------------|
| `cron_schedule` | Schedule any persistent LazyOwn command at HH:MM (or `every:<seconds>`/crontab) in the campaign cron store; fires from the loop or daemon ticker (add/list/remove) |
| `daemon` | Manage the unified background daemon: file watcher + event engine + heartbeat in a single process |

### AI Agents & Delegation

| Tool | Description |
|------|-------------|
| `run_agent` | Delegate a goal to an autonomous AI sub-agent (Groq or Ollama) that runs LazyOwn commands independently until complete |
| `agent_status` | Check status of a running or completed sub-agent: status, iterations, last action |
| `agent_result` | Read the full result of a completed sub-agent: final answer + complete action log |
| `list_agents` | List recent sub-agents with status, goal, backend, and iteration count |
| `llm_ask` | Ask a satellite LLM (Groq or local deepseek-r1:1.5b) to reason about a goal using LazyOwn tools |

### SWAN — MoE + RL Adaptive Routing

| Tool | Description |
|------|-------------|
| `swan_run` | Route a task to the best expert via MoE+RL selection and execute it. Returns expert output + routing metadata (expert chosen, detection %, RL reward) |
| `swan_ensemble` | Run N experts in parallel, synthesize their outputs via weighted aggregation. Reports consensus confidence and best expert |
| `swan_status` | Show SWAN system state: expert weights, RL epsilon (exploration rate), per-expert performance EMA, temperature, total routing calls |
| `swan_route` | Preview which expert would be selected for a task without executing. Returns top-4 candidates with adjusted weights and latency |

### Event Engine

| Tool | Description |
|------|-------------|
| `poll_events` | Read events from the LazyOwn Event Engine (generated when command patterns match detection rules) |
| `ack_event` | Mark an event as processed so it won't appear in future polls |
| `add_rule` | Add or update an event detection rule (define what patterns trigger which events) |
| `heartbeat_status` | Check whether the LazyOwn Heartbeat process is running (PID + event counts) |

---

## Architecture

```
Claude (frontier model / Borg Queen)
       |
       | MCP protocol (154 tools)
       v
lazyown_mcp.py  ──────────────────────────────────────────────────────┐
  auto_loop                                                            │
    ├── OS detection gate (ping TTL -> os_id -> payload.json)         │
    │     linux: TTL<=64  |  windows: TTL<=128  |  unknown: skip      │
    ├── policy engine (lazyown_policy.py)                             │
    │     detection-aware reward shaping: reward→0 when detect≥70%   │
    ├── reactive engine (modules/reactive_engine.py)                  │
    │     detects AV/EDR, privesc hints, creds, new hosts             │
    ├── bridge catalog (modules/lazyown_bridge.py)                    │
    │     347 commands × 11 phases × MITRE mapping × os_hint filter   │
    ├── parquet knowledge (lazyown_parquet_db.py)                     │
    │     session history + GTFOBins + LOLBas + ATT&CK techniques     │
    ├── SWAN MoE+RL router (skills/swan_agent.py)               NEW   │
    │     MoERouter: softmax expert selection with temperature anneal  │
    │     RLTrainer: Q-learning Q(s,a) update per step                 │
    │     DetectionOracle: sigma-lite rule pre-execution check         │
    │     EnsembleMode: N experts in parallel → synthesised output     │
    ├── LLM recommender (lazyown_llm.py — Groq / Ollama)             │
    └── session reader (modules/session_reader.py)                    │
                                                                       │
autonomous_daemon.py ────────────────────────────────────────────────  │
  Role 1: ObjectiveLoop   — watches objectives.jsonl                  │
  Role 2: ExecutionEngine — command cascade + RL feedback per step    │
    ├── ReactiveSelector  (priority 1)                                │
    ├── UnifiedBrainSelector  (shared modules.selection cascade:      │
    │       cred_spray, playbook, adversary, intel, poc, edb,         │
    │       atomic, technique_chain, technique, module, lazyscript,   │
    │       chain, parquet (past successes), bridge (catalog+MITRE))  │
    ├── SWANSelector      (MoE+RL best expert)                       │
    ├── LLMSelector       (Groq/Ollama fallback)                     │
    └── FallbackSelector  (static OS map)                            │
  Role 3: WorldModelWatcher — graph centrality + pivot candidates     │
  Role 4: DroneCoordinator — hive drone spawning on findings          │
                                                                       │
hive_mind.py — Multi-Agent Hive Mind ───────────────────────────────  │
  QueenBrain (Claude)                                                  │
    └── ConsensusProtocol — weighted voting for high-risk actions      │
  DronePool (Groq/Ollama agents — parallel execution)                 │
  HiveMemory — LazyHebb (semantic) + SQLite (episodic) + Parquet     │
  EpisodeReflectionEngine — post-campaign lesson extraction           │
                                                                       │
LazyOwn framework ─────────────────────────────────────────────────────┘
  lazyown.py (shell)         pwntomate.py (parallel service exploitation)
  lazyc2.py (C2 server)      modules/ (Python modules)
  lazyaddons/ (YAML tools)   lazyadversaries/ (privesc YAML)
  plugins/ (Lua)             parquets/ (techniques, GTFOBins, LOLBas)
  sessions/ (implant CSVs, world_model.json, RL Q-table, hive memory)
```

### Kill-chain phase order (bridge catalog)

```
os_detect → recon → enum → exploit → postexp → cred → lateral → privesc → persist → exfil → c2 → report
```

### OS detection (pre-recon)

The autonomous daemon probes the target with a single ICMP packet before any tool
selection occurs. The TTL value determines the platform:

| TTL range | Inferred OS |
|-----------|-------------|
| <= 64 | Linux / Unix / macOS |
| 65 – 128 | Windows |
| > 128 | Unknown / network device |

The result is written to `world_model.json` as `os_hint` and propagated to the
bridge catalog (`os_hint` filter), fallback selector (OS-specific tool map), and
reactive engine (platform argument). Commands such as `winpeas`, `evil-winrm`,
and Kerberos tooling are never dispatched against Linux targets, and vice-versa.

### Reactive decision priority

| Priority | Action | Trigger |
|----------|--------|---------|
| 1 | `escalate_evasion` | AMSI / Defender / CrowdStrike detected in output |
| 1 | `run_command` | sudo NOPASSWD / SUID / polkit / token impersonation found |
| 2 | `record_cred` | Password or NTLM hash extracted from output |
| 3 | `add_host` | New RFC1918 IP discovered in output |
| 3–4 | `switch_tool` | Connection refused / auth failed / command not found |

---

## Supported Modules (modules/)

| Module | Role |
|--------|------|
| `obs_parser.py` | Parse tool output into typed findings (SERVICE_VERSION, CVE, PATH, CRED, ERROR) |
| `world_model.py` | Track engagement state: hosts, services, credentials, phase, network graph + pivot candidates |
| `reactive_engine.py` | Signal detection + reactive decision generation |
| `session_reader.py` | Read C2 implant CSVs, task board, discovered hosts |
| `lazyown_bridge.py` | Full command catalog with phase/service/OS/tag/MITRE metadata (347 commands, 11 phases) |
| `event_engine.py` | Rule-based event detection over LazyOwn command output |
| `recommender.py` | Groq/Ollama command recommendation |
| `timeline_narrator.py` | AI-written timeline narration |
| `session_state.py` | Aggregated session state snapshot |
| `session_rag.py` | Keyword RAG over sessions/ — incremental indexing, search, auto_loop context injection |
| `threat_model.py` | Blue team threat model builder: assets × risk scores, MITRE TTPs, IOC registry, Sigma-lite detection rules |
| `detection_oracle.py` | Blue Team Mirror: predicts detection probability before execution using 17 Sigma-lite rules. Enables detection-aware reward shaping in the policy engine and SWAN |
| `moe_router.py` | Mixture-of-Experts router: temperature-scaled softmax selection across groq_fast, groq_powerful, groq_deepseek_r1, ollama_reason, groq_gemma. Performance EMA per (expert, task_type) pair |
| `rl_trainer.py` | Q-learning trainer for expert routing: tabular Q(s,a) updates per execution step, epsilon-greedy exploration with decay, detection penalty λ=0.5, persists to sessions/expert_qvalues.json |

---

## Running Tests

```bash
# Core framework tests (60 tests)
python3 -m pytest tests/test_core_modules.py -v

# MoE + RL + SWAN + Detection Oracle tests (48 tests)
python3 -m pytest tests/test_moe_rl_swan.py -v

# Full suite
python3 -m pytest tests/ -v
# Expected: 108+ tests passing
```
