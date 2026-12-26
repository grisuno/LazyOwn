# modules

Python modules invoked by the CLI via `run <name>`, imported by `lazyc2.py`
at startup, or called from the autonomous daemon. This directory is the
extension point for features that are too large or too specialised to live in
`lazyown.py` or `utils.py` directly.

## Subdirectories

| Directory | Contents |
|-----------|---------|
| `backdoor/` | C source and headers for the Linux backdoor (`backdoor.c`, `server.c`, `keylogger.h`). Built with the included `Makefile`. |
| `rootkit/` | Linux kernel module rootkit research code (`mr.c`, `mrhyde2.c`, `modules.order`). For authorized kernel-level testing only. |
| `win_rootkit/` | Windows ring-3 rootkit sources (`mrhyde.c`, `win_ring3_rootkit.c/.cpp/.cs`). Cross-compiled for Windows target testing. |
| `cgi-bin/` | CGI-exploitable templates used in web application testing scenarios. |
| `integrations/` | Third-party tool bridges: MISP export, Nuclei scanner bridge, Searchsploit wrapper. |
| `sessions/` | Session-scoped module outputs written during an engagement (not the top-level `sessions/` directory). |
| `templates/` | Jinja2 template fragments used by module-level report generators. |
| `wordlist/` | Wordlist generation and mutation utilities. |

## Key modules

| File | Purpose |
|------|---------|
| `collab_bp.py` | Flask blueprint for multi-operator real-time collaboration: SSE event stream, target locking, operator registry, publish endpoint, team dashboard UI at `/collab/`. |
| `dashboard_bp.py` | Flask blueprint for the operator web dashboard at `/dashboard/`. |
| `c2_profile.py` | Malleable C2 profile parser and bridge catalog. Feeds both autonomous runtimes with phase-tagged commands via the shared `modules/selection/bridge.py` selector. |
| `live_surface.py` | Pure builder that projects `sessions/world_model.json` into a vis-network payload (nodes/edges/stats) for the live attack-surface graph. Reuses `world_model.NetworkGraph` for degree centrality; flags compromised hosts and high-centrality pivots with `pulse`. Served by the `/surface_live` and `/api/surface_live` routes. |
| `world_graph.py` | World-model-only projection for the C2 3D explorer: hosts, services, findings, CVE context and every ingested BloodHound collection, without loop tasks/objectives/log noise. Served by `/world3d` and `/api/world_graph`; reuses the intel fusion ReadMenator payload. |
| `session_reclaim.py` | Pure, auditable planner behind the `clean` command. Partitions the top-level `sessions/` directory into three tiers: `protected` (scaffolding, secrets, operator identity, `soul.md`) never removed, `sensitive` (captured credentials, evidence, findings, intel, operator notes, campaign memory) removed only with `--all`, and `reclaim` (generated reports/plans/digests, scans, transcripts, atomic runs, loop state, implant builds, logs, caches, the C2 traffic archive) removed by `--force`. `build_plan` drives the dry-run preview; `remove_entries` deletes in-process with no shell and escapes crafted filenames on display. |
| `agent_runner.py` | Groq / Ollama agent execution harness. Manages prompt construction, tool-call loops, and result formatting. |
| `ai_model.py` | LLM client abstraction. Dispatches to Groq, Ollama, or local DeepSeek depending on `payload.json` flags. |
| `apt_playbooks.py` | APT playbook engine: list, validate, run, and report on YAML-defined adversary simulations backed by `playbooks/*.yaml`. |
| `atomic_enricher.py` | Enriches Atomic Red Team tests with MITRE ATT&CK context from the parquet knowledge bases. |
| `advisory_feeds.py` | Advisory feed scrapers and CVE searchers extracted from `utils` (`exploitalert`, `packetstormsecurity`, `nvddb`, `find_ss`/`find_ea`/`find_ps`, `scrape_news`). |
| `llm_yaml_repair.py` | LLM response to playbook pipeline extracted from `utils` (`query_ollama`, YAML pre-process/repair, manual extraction, synthetic playbook, `save_playbook`). |
| `bot.py` | Flask chatbot endpoint logic. Used by the AI bots routes in `lazyc2.py`. |
| `c2_builder.py` | Generates malleable C2 profile variants and beacon configuration files. |
| `categories.py` | Maps CLI commands to MITRE ATT&CK tactics. Used by the bridge catalog and the kill-chain phase guide. |
| `collab_bp.py` | See `collab_bp` above. |
| `config_store.py` | Thread-safe facade over `core.config` for `payload.json` reads/writes. Same get/set/reload API, parsing and atomic persist delegated to `core.config`. |
| `cve_matcher.py` | Matches discovered service versions against the local NVD cache and the parquet CVE dataset. |
| `detailed_search.py` | Full-text search across `sessions/` artefacts and the parquet knowledge bases. |
| `lazyaddon_creator.py` | Generates `lazyaddons/*.yaml` from a GitHub URL by fetching repo metadata and inferring install/execute commands. |
| `lazy_exploit.py` | Materializes and executes embedded addon Python declared in top-level `lazyexploit`; writes traceable `sessions/lazyexploit/lazyaddon_<name>_lazyexploit_*.py` scripts and the `runs.jsonl` audit ledger. |
| `obs_parser.py` | Observation parser. Converts raw tool output (nmap, gobuster, etc.) into typed `Finding` objects consumed by `world_model.py`. |
| `playbook_engine.py` | YAML playbook executor. Derives playbooks from the current world model, executes steps, and records outcomes. |
| `world_model.py` | Engagement world model: hosts, services, credentials, phase, objectives. Serialised to `sessions/world_model.json`. |
| `world_model_compact.py` | Deterministic compact serializer for the full world model (`render_compact`, `render_full_block`, `host_lines`, `session_artifacts`): deterministic TSV sections with priority budgeting, stable ordering, fenced prompt output, redacted credential availability and the session artefact index. |
| `campaign_events.py` | SQLite campaign event catalog (`campaign_events` table in `sessions/db/loop_state.db`) seeded from `config/campaign_events.yaml`, pure filter matcher over `engine_events`, trigger seeds, `publish_event` through OutcomeBus and `recent_events` compaction. |
| `campaign_cron.py` | Persistent campaign cron (`campaign_cron`/`campaign_cron_runs` tables): `HH:MM`, `every:<seconds>` and 5-field crontab schedules, atomic due claims, misfire policy, command/chain/task jobs, apscheduler or stdlib ticker and one-time legacy MCP cron import. |
| `exploitgym_gym.py` | Adaptive wrapper for the ExploitGym benchmark (userspace/V8/kernel exploit tasks). Readiness checks, task listing/pull/run, flag verification, and ELO scoring via `redteam_gym`. Containerised tasks only. |
| `redteam_gym.py` | Gamified pentest training: challenge definitions, ELO/karma scoring, leaderboard. Shared scoring reused by ExploitGym via `record_external_attempt`. |
| `amsi.c` | AMSI bypass research code (C, compiled for Windows testing). |

## Adding a module

1. Place the `.py` file here.
2. If the module provides a Flask blueprint, register it in `lazyc2.py` with
   `app.register_blueprint(bp, url_prefix="/your-prefix")`.
3. If the module is invoked from the CLI, add a `do_<name>` wrapper in
   `lazyown.py` that delegates to `run_command("python3 modules/name.py ...")`.
4. If the module needs `payload.json` values, import `Config` from
   `core.config` and call `Config(load_payload())` — do not read the file
   directly.
5. Single-feature helpers belong here; cross-cutting helpers shared with the
   C2 belong in `utils.py`.
