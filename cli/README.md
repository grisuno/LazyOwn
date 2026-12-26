# cli

Shell-layer extensions for the LazyOwn cmd2 CLI. Every file here plugs into
`LazyOwnShell` without touching the shell skeleton in `lazyown.py` directly. The
layer follows strict Dependency Inversion: each module depends on small
`typing.Protocol` interfaces rather than on the concrete shell class.

## Files

| File | Purpose |
|------|---------|
| `wizard.py` | Guided first-run setup. Walks the operator through rhost, lhost, domain, device, os_id, api_key, and SecLists paths. Auto-detects lhost from the routing table. Zero imports from `lazyown.py` or `lazyc2.py`. |
| `doctor.py` | Preflight environment health check behind the `doctor` command. Validates the *installation* (Python version, active virtualenv, importable packages, C2 certificates, payload.json, SecLists, external tooling) where `wizard --check` validates the *configuration*. Delegates binary and SecLists detection to `wizard.py` (single source of truth); pure check functions return `CheckResult` objects with injected probes so they are unit-testable. Zero imports from `lazyown.py` or `lazyc2.py`. |
| `scope_guard.py` | Re-export shim: the authorization scope guard behind the `scope` command now lives in `core/scope_guard.py` (core must not import upward from `cli`). Before every offensive command runs, `ScopeGuard.evaluate` checks the active `rhost` against the authorized scope (`payload.json["scope"]`: CIDR/IP/hostname entries, `*.` wildcards) under the `scope_enforcement` posture (`off`/`warn`/`enforce`). Fail-open: a no-op while the scope is empty or the mode is `off`, so existing campaigns are unaffected until a scope is defined. Offensive/benign classification is pure data (`OFFENSIVE_CATEGORIES`) plus `build_offensive_commands`; the shell injects the predicate. Zero imports from `lazyown.py` or `lazyc2.py`. Wired into `LazyOwnShell.onecmd_plus_hooks` (the single command chokepoint). |
| `command_registration.py` | `CommandRegistrationMixin` for `LazyOwnShell`. Single-responsibility home for turning on-disk artefacts into live `do_<name>` commands: `tools/*.tool` pwntomate definitions, Lua plugins, `lazyaddons/*.yaml` addons, and `lazyadversaries/*.yaml` emulations. Reads live config from `self.params`; owns `SHELL_BUILTIN_TOKENS`. Unit-testable without the full shell (`tests/test_command_registration.py`). |
| `scope_shell.py` | `ScopeShellMixin` for `LazyOwnShell`. Thin shell-bound layer binding the pure scope policy in `scope_guard.py` to the live cmd2 shell: builds the offensive-command set from cmd2 categories, authorizes each command against the live payload scope (`_scope_check`), renders decisions, and backs the `scope` verb (`complete_scope`, `_scope_entries/_scope_save/_scope_render`). Tests: `tests/test_scope_guard_integration.py`. |
| `command_chaining.py` | `CommandChainingMixin` for `LazyOwnShell`. Implements the `cmd1 && cmd2` short-circuit chain operator: quote-aware split (`_split_and_chain`), sequential dispatch with first-failure short-circuit (`_run_and_chain`), and the unknown-command guard (`_chain_part_exists`). Each part re-enters `onecmd_plus_hooks` so aliases/scope/placeholders apply per command. Unit-testable (`tests/test_command_chaining.py`). |
| `chain_prompt.py` | `ChainPromptMixin` for `LazyOwnShell`. Shell-bound wiring of interactive chain mode: builds the `ChainPromptEngine` (`_build_chain_prompt_engine`), resolves world-model-driven next steps through `CommandChain` (`_chain_resolver`), offers the first step at boot (`_chain_boot_prompt`), mirrors the chain-active flag into the tips engine (`_sync_chain_active`), and runs the accept/override loop after a command (`_maybe_chain_prompt`). Pure chain policy stays in `chain_mode.py`. Unit-testable (`tests/test_chain_prompt.py`). |
| `autosuggest_shell.py` | `AutosuggestMixin` for `LazyOwnShell`. Shell-bound wiring of the ghost-text autosuggestion surface: reads the recent-command transcript (`_read_recent_commands_for_autosuggest`) and feeds shell state (last command, phase, target, OS hint) into the engine (`_refresh_autosuggest`). Provider logic stays in `autosuggest.py`; invoked from the forwarding CommandSets. Unit-testable (`tests/test_autosuggest_shell.py`). |
| `shell_scripts.py` | `ScriptEntrypointsMixin` for `LazyOwnShell`. Legacy `run_<script>` entrypoints (`run_lazynmap`, `run_lazyattack`, ...) behind the `run` command and the `scripts` property; `cli/commands/session_ops.py` resolves `run_<script_name>` dynamically, so they stay shell attributes and are never `do_*` commands. Split out of `lazyown.py`. |
| `session_lifecycle.py` | `SessionLifecycleMixin` for `LazyOwnShell`. Shell-bound wiring of at-rest session protection and gym teardown: SIGTERM/SIGHUP handlers that encrypt before re-raising (`_install_crypto_signal_handlers`), the decrypt-on-login / encrypt-on-close pair (`_run_auto_decrypt`/`_run_auto_encrypt`), and interactive-only gym cleanup (`_run_gym_cleanup`). Encryption stays in `auto_crypto.py`, teardown in `modules/gym_cleanup.py`. Unit-testable (`tests/test_session_lifecycle.py`). |
| `ux_logging.py` | `ux_debug(context, exc)` — the one home for the swallowed-UX-exception DEBUG log pattern (`lazyown.ux` logger). Shared by `lazyown.py` and the shell mixins so the wrapper is not duplicated per module. |
| `aliases.py` | Dynamic alias resolver. Alias templates keep `{rhost}` / `{lhost}` placeholders and are rendered against `self.params` at execution time. `DynamicAliasResolver` + `cli/aliases.yaml` drive this. |
| `aliases.yaml` | Declarative alias definitions consumed by `aliases.py`. |
| `graph_advisor.py` | Reads `graphify-out/graph_lazyown.json` and answers three queries: fuzzy node search, graph neighbour walk, and next-step recommendation weighted by recent activity. Caches by `(path, mtime)`. Consumed by `recommendation_signals.py` as one of four signals. |
| `recommendation.py` | **Single source of truth for "what next".** `RecommendationEngine` fuses every signal (graph proximity, learned policy category priors, nmap trigger-matched recon plan, static kill-chain tables) into one ranked `Recommendation` list with full provenance. Two-tier fusion: concrete-action signals propose commands; the policy signal proposes kill-chain *categories* that up-weight matching actions. Pure module — zero heavy imports, every weight in `EngineWeights`. |
| `recommendation_signals.py` | The four `RecommendationSignal` adapters (`GraphSignal`, `PolicySignal`, `ReconPlanSignal`, `KillChainSignal`) plus `build_default_engine` / `build_context`. Each adapter imports its backend lazily and degrades to an empty proposal list when absent, so the engine is always available. The one entry point every consumer (`recommend_next` CLI verb, MCP `lazyown_recommend_next`) calls. `recommend_with_evidence()` is the reuse-friendly convenience the evidence hints call with a pre-built engine so the hot post-command path never rebuilds the engine. |
| `reactive_hints.py` | `register_postcmd_hook` callback. After every `do_*` fires, prints next-step suggestions. The kill-chain tables (`_KILL_CHAIN_NEXT` / `_PHASE_PRIORITY`) it owns are the single source consumed by both `command_chain.py` and the engine's `KillChainSignal`. Controlled by `enable_inline_hints`. Also hosts the **evidence hints** (`EvidenceHint`, `confidence_from_score`, `build_evidence_hints`, `render_evidence_hints`): they render each suggestion as `verb  N%  reason  sources` from the fused `RecommendationEngine` output instead of a bare name list. `confidence_from_score` maps the unbounded fused score through a saturating curve to an honest 0-100 confidence. Toggled by `hint_evidence` in `payload.json` (default on); `tips_engine.py` prefers them and falls back to the bare-name line when the engine yields nothing. |
| `dashboard_tui.py` | Full-screen Textual TUI dashboard. Launched by the `dashboard` CLI command. Refreshes every 5 seconds. Reads `payload.json`, `sessions/world_model.json`, `sessions/tasks.json`, `sessions/autonomous_events.jsonl`, session CSV, and credential files. Renders the daemon reasoning stream (`reasoning_stream.py`) and the self-populating kill chain (`killchain.py`). |
| `reasoning_stream.py` | Pure parser over `sessions/autonomous_events.jsonl`. Turns daemon `_emit` events into compact `ReasoningEntry` records (command, phase, selector rationale, RL reward) for the dashboard reasoning panel. No rendering, no `lazyown.py`/`lazyc2.py` imports. |
| `killchain.py` | Derives kill-chain phase progress (`done`/`active`/`pending` plus per-phase activity and reward) from the daemon event stream, with a world-model fallback. Centralizes the canonical `DEFAULT_PHASES` order consumed by `dashboard_tui.py`. |
| `surface_graph.py` | Network surface graph reader. Composes the same `c2 → client → host → port → service` taxonomy that `templates/index.html` renders with `vis.js`, but builds it from `sessions/hostsdiscovery.txt`, `sessions/scan_discovery*.csv`, per-implant `sessions/<id>.log`, and `payload.json`. Pure data layer — returns dataclasses + `to_dict()` for any renderer. |
| `surface_tui.py` | Renderer for `surface_graph`. Three modes: `render_static` (Rich tree printed once), `launch_tui` (full-screen Textual explorer with selectable detail pane), and `render_json` (JSON dump). Powers the `surface` cmd2 command. |
| `cli_enhancements.py` | Fuzzy command finder (`fz`), interactive parameter form (`form`), live scan tail (`status_tail`), log grep (`grep_log`), hot addon reloader (`reload_addons`), and payload-aware Tab completer. |
| `fuzzy_picker.py` | Curses-driven fuzzy dropdown anchored at the bottom of the terminal. Opens on Tab when two or more completions exist. Navigation: arrow keys, Page Up/Down, Backspace to refine, Enter or Tab to insert. |
| `palette.py` | Phase-aware command palette. Reads the command index and filters by engagement phase. |
| `palette_command.py` | cmd2 command and Tab-completer for the `palette` verb. |
| `palette_graph.py` | Graph-backed palette scoring. Merges fuzzy text rank with graph centrality. |
| `palette_telemetry.py` | Records palette usage to improve future ranking. |
| `banner_config.py` | Powerlevel10k-style prompt segment wizard. Manages the neon-box prompt configuration stored in `payload.json`. Prompt contract: `render_prompt(payload, config, readline_safe)` defaults to raw ANSI because the shell runs on cmd2/prompt_toolkit, which parses ANSI natively and paints SOH/STX bytes as visible `^A`/`^B`. `readline_safe=True` is opt-in for genuine GNU-readline consumers only; it fences ANSI escapes, never newlines. `strip_readline_markers()` restores display text; `strip_ansi()` strips ANSI plus markers. Tests: `tests/test_banner_config.py`, `tests/test_prompt_readline_markers.py`. |
| `exploit_advisor.py` | Suggests exploits based on discovered service versions. Backed by the parquet knowledge bases. |
| `orchestrator_assets_cron.py` | `CronTabMixin` for the lazy_orchestrator console: Cron tab table plus add/toggle/run-now/remove/scheduler actions backed by `modules.campaign_cron`. |
| `engagement_hooks.py` | Pre/post-command hooks that update `sessions/world_model.json` after each command. |
| `ops_commands.py` | Operational commands loaded as a cmd2 `CommandSet`. |
| `protips.py` | Context-sensitive tips printed below the prompt. |
| `registry.py` | Central registry of CLI extensions. Used by `lazyown.py` to auto-discover and wire command sets. |
| `show.py` | Display helpers for tabular output inside the shell. |
| `assign.py` | `assign` and `set` command logic extracted for reuse. |
| `command_index.json` | Pre-built index of every `do_*` command, alias, addon, and plugin. Rebuilt by `scripts/build_command_index.py`. |
| `commands/` | cmd2 `CommandSet` subpackage. See `commands/README.md`. |

## Design rules

- No file in `cli/` may import `lazyown.py` or `lazyc2.py`.
- Output goes through `rich.console.Console`, never raw `print()`, so ANSI
  handling is correct on all terminals and piped output.
- Graph-dependent features (`reactive_hints`, `graph_advisor`, `palette_graph`)
  degrade silently when `graphify-out/graph_lazyown.json` is absent — no
  error, no output.
- `wizard.py` takes a `params: dict` and a `save: Callable` injected by the
  caller. It never reads `payload.json` directly.

## Rebuild the command index

```bash
python scripts/build_command_index.py
```

Run this after adding a new `do_*` command, alias, addon, or plugin so Tab
completion and `fz` reflect the change immediately.


## Operator UX contracts (relocated from CLAUDE.md)

## 15b. Operator UX

### Inline reactive hints — `cli/reactive_hints.py`
`register_postcmd_hook` prints one dim line after each `do_*`:
```
  ↳ do_gobuster · do_enum4linux · do_ffuf
```
- Suggestions from `GraphAdvisor.suggest_next()`.
- `SKIP_COMMANDS` (help/exit/dashboard/set/palette/…) never produce hints.
- Toggle: `enable_inline_hints` in `payload.json` (default `true`).
- Missing graph → no-op. Latency < 1 ms after first load.
- Public surface: `render_inline_hints(advisor, last_command, limit, enabled)`. Output via `rich.console.Console`. Hook returns `data` unchanged (cmd2 passes `PostcommandData` by reference).

### Dashboard TUI — `cli/dashboard_tui.py`
`dashboard` cmd launches Textual app (blocking, **Q** quits). `LazyOwnDashboard(App)` accepts `payload_path` + `sessions_dir`. Widgets: `TargetPanel` → `KillChainPanel` + `ConfigPanel` → `CommandsPanel` → `OpsPanel` → `HintBar`. `_do_refresh()` on mount + every `REFRESH_INTERVAL` (5s) via `set_interval`. Entry: `launch(payload_path, sessions_dir)`. Requires `pip install textual`.

Pure helpers (tested independently): `_read_json`, `_read_recent_commands`, `_count_lines_in_glob`, `_beacon_count`, `_graph_hints`.

---



## Usability contracts (ambient coaching, phase labels, doc counts)

- **Coaching levels** — `cli/tips_engine.py` owns `HINTS_LEVEL_ON`/`HINTS_LEVEL_MINIMAL`/`HINTS_LEVEL_OFF` plus `UI_HINTS_LEVELS` and `DEFAULT_UI_HINTS`. `TipsConfig.hints_level` is the engine's state; the shell mirrors `payload.json["ui_hints"]` into it before every `render()`. Semantics: `off` suppresses every surface, `minimal` runs only the autosuggest accelerator (press `.`), `on` runs everything (killchain hints, contextual tips, curiosity reveal, ELO/karma/badges). Unknown values fold to `on`; there is no fourth level. Tests: `tests/test_tips_engine.py::TestHintsLevelGating`.
- **Phase labels** — `cli/phase_labels.py` owns the canonical `PHASE_LABELS` mapping (keys are the `phase_to_commands` buckets of `cli/command_index.json`) and the `phase_label()` helper. `cli/contextual_help.py` and `cli/tips_engine.py` import it and must never define a divergent local map. Tests: `tests/test_phase_labels.py`.
- **Doc counts** — `scripts/sync_doc_stats.py` is the doc-number guardian. `canonical_command_count()` reads `cli/command_index.json["totals"]["unique_commands"]` (never re-count the AST independently). `--print` is read-only and returns before writing; `--check` is wired into `.github/workflows/lint.yml`. Tests: `tests/test_sync_doc_stats.py`.
- **Command index hygiene** — `scripts/build_command_index.py` skips `BaseHTTPRequestHandler` subclasses so exfiltration HTTP verbs (`do_GET`, `do_POST`, `do_OPTIONS`) never surface as operator commands. The goal-oriented discoverability command is `do_command_explorer` (the accidental duplicate `do_explore` was renamed). Tests: `tests/test_command_palette.py`.
- **Onboarding** — operator identity in `cli/wizard.py` is optional (skip → anonymous); `wizard --quick` auto-detects defaults without prompts; post-wizard next-steps list `doctor` first.
- **Mutation gate** — `tests/run_mutation_ux_usability.py` reverts each fix above and asserts the matching test kills the mutant.

## Terminal / prompt / TUI / GUI improvement plan

Status: phase 1 applied. Phases 2-4 are scoped work items; each ships under
SDD+TDD+BDD with a mutation gate before merge.

- **Phase 1 (done)** — Fix `^A`/`^B` leak in the cmd2 prompt. Root cause
  (corrected after first attempt): the shell runs on cmd2 4.x with
  prompt_toolkit, which parses ANSI natively and paints SOH/STX bytes as
  visible glyphs — readline markers are pollution on every prompt path,
  not just around newlines. Fix: `render_prompt` defaults to raw ANSI
  (`readline_safe=True` opt-in for genuine GNU-readline consumers only);
  same treatment for the second marker source,
  `StatusBarRenderer.render_prompt` / `StatusBarManager.render_prompt`,
  which prepend ANSI on every precmd hook. Markers centralised in
  `BannerConfig` / `StatusBarConfig`. Spec: this section. Tests:
  `tests/test_prompt_readline_markers.py` (8 tests) plus updated
  `StatusBarRendererSpec`. Validation: byte-level check (`\x01`/`\x02`
  absent, prompt_toolkit `ANSI()` parses, stripped layout matches the
  spec); mutants (default `True`, newline fencing) killed.
- **Phase 2 (done)** — Suggestion dedupe audit: the five-hook unification
  behind `TipsEngine.render()` via `_unified_tips_hook` was already in
  place and is kept as the single postcmd path; residual drift fixed:
  `THEME_ORDER` moved to `cli/themes.py` as the single source of truth
  (`cli/tui_theme.py` re-exports), so new themes surface in listing and
  cycle automatically. Tests: `ThemeOrderTests` in
  `tests/test_tui_themes.py` (order covers `THEMES` exactly once;
  re-export identity).
- **Phase 3 (done, GUI/XSS slice)** — `templates/index.html`: central
  `safeHtml()` helper (DOMPurify with text fallback) now guards every
  LLM/command/error `innerHTML` sink (`/lazybot`, `/lazyreport`,
  `/vuln`, general, chatbot, script, search, redop, task, terminal
  mirror). `/csv_to_html` was already server-escaped. Tests:
  `tests/test_gui_xss_sinks.py` fails on any raw interpolation.
- **Phase 4 (open)** — Web GUI follow-ups: CSP header in `lazyc2.py`
  responses, `trusted_types` policy, and moving remaining inline event
  handlers out of the template.
