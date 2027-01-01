# config/

Build-time default constants for the framework, stored as data instead
of literals scattered through commands.

- `defaults.toml` is the single source of truth for fallback ports,
  wordlists and well-known paths. Edit it with any text editor; no
  Python change is required.
- `core/defaults.py` is the only reader. Commands must call its typed
  helpers (`default_lport()`, `rockyou_wordlist()`, ...) instead of
  hardcoding values.
- `orchestrator.yaml` `swarm` section holds the flag-gated swarm defaults (disabled by default, role model floors, backpressure thresholds, main/small serving presets). `apt_emulation_matrix.yaml` defaults to `local_14b` with a documented `local_30b_moe` (`--n-cpu-moe`) preset.
- `campaign_events.yaml` is the declarative campaign event catalog and event-trigger policy seed (`id`, engine `kind`, `match` filters, `trigger` agent/message/action/tools/window). It materializes into `campaign_events` in `sessions/db/loop_state.db`; operator toggles persist in SQLite and reseeding never re-enables a disabled event.
- `beacon_loop.yaml` is the editable beacon_loop playbook ladder: per-platform (`linux`/`windows`) ordered action lists per phase (`awareness`, `discovery`, `privesc`, `docker_escape`, `exfil`, `persistence`) plus goal-gate keywords. Read by `modules/beacon_loop_actions.py` (mtime cache, metacharacter/forbidden-token policy on write) and edited from the lazy_orchestrator **Beacon loop** tab and the Flask `/loop/configurator` page; capability prefixes (`netconfig:`, `bof:`, ...) must stay quoted in YAML.
- Live engagement values always win: commands read `payload.json`
  first (via `assign`) and fall back to these defaults only when the
  key is unset. The TOML file itself is never rewritten at runtime;
  the `defaults` CLI command and `GET/POST /api/defaults` inspect and
  override through `payload.json`.
