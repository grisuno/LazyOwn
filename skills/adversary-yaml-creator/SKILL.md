---
name: adversary-yaml-creator
description: "Create LazyOwn adversary YAMLs in one shot: APT playbooks (playbooks/apt_*.yaml), orchestration chains (chains/*.yaml) and exploit definitions (exploits/*.yaml). Knows the exact schemas, token grammars and the four validation gates. For lazyaddons use /lazyaddon-creator instead."
trigger: /adversary-yaml-creator
---

# /adversary-yaml-creator

Given an adversary name, a target service, or a CTF goal, write the YAML that makes
LazyOwn act on it: one exploit definition, one orchestration chain, and (for APT
groups) one playbook. No iteration: copy the real schema below, run the self-checks,
write the files. The three engines reload catalogs on load, so a valid file is
production on the next rank/sweep.

## What to create for each input

| Input | Files |
|-------|-------|
| APT group (not yet in playbooks/) | `playbooks/apt_<slug>.yaml` + `chains/apt_<slug>.yaml` |
| Exploitable service/CVE (not yet in exploits/) | `exploits/<id>.yaml` |
| CTF goal / lab path (not yet in chains/) | `chains/<goal>.yaml` (+ paired fallback chain when the path has a quieter variant) |
| Operator tool (installed CLI, GitHub tool) | use `/lazyaddon-creator` instead |

Naming: `^[a-z][a-z0-9_]{0,63}$`, filename equals the identifier. One file per
artifact. Never guess versions or exploit outcomes: `versions: []` means any.

## File 1 — playbooks/apt_<slug>.yaml

Schema consumed by modules/apt_playbooks.py (AptPlaybookEngine). Keys are slugified
(`Sandworm Team` -> `sandworm_team`), so chain `defaults.playbook` uses the slug.

```yaml
apt_name: Crowdstrike-Threat
aliases: []
source_urls: [https://attack.mitre.org/groups/G0000]
description: One paragraph, who/why/how.
platforms: [windows, linux]
phases:
- name: initial_access            # killchain-style phase name
  technique_id: T1190
  technique_name: Exploit Public-Facing Application
  description: What this phase does for this group.
  atomic_tests:
  - atomic_id: T1190              # ART guideline id; manual:true means operator pastes the command
    name: Short label
    manual: true
  caldera_abilities:              # optional
  - ability_id: "<uuid>"
  detection_hints:
  - Concrete observable behaviour
```

Set `manual: true` unless the technique maps to a lab-runnable atomic test you have
verified exists under an `atomic_id` that emulation knows.

## File 2 — chains/<name>.yaml

Schema v2, consumed by modules/chain_registry.py + modules/chain_runner.py via
`apt_chain <name> <target>`. Validation is strict: unknown enabled/chains fail to load;
`fallback` and `extends` targets must exist as sibling files; a chain is never its own
fallback; self-extends is an error.

```yaml
name: ctf_mymachine            # == filename
version: 2
description: One line goal.
enabled: true
tags: [ctf, golden-path]
platforms: [linux]
total_timeout: 3600            # seconds, <= 86400
vars:                          # optional; every var becomes a shell-quoted token
  wordlist: /usr/share/wordlists/dirb/common.txt
fallback: ctf_mymachine_quiet  # optional; file MUST exist
extends: apt_chain             # APT chains only; own steps replace the parent wholesale
defaults:
  playbook: <apt-slug>
steps:
- id: bind                     # ^[a-z][a-z0-9_]{0,63}$
  phase: recon                 # recon | enum | exploit | post_exploitation | ...
  run: assign target {target}  # {target}, {playbook}, vars, later captures all resolve; shell-quoted
  timeout: 300                 # seconds, <= 3600
  retries: 1                   # 0-5
  continue_on_error: true      # keep the chain alive on soft failures
  parallel: true               # runs concurrently with other parallel steps
  skip_if_exists: sessions/scan_{target}.nmap.xml
  capture: step_output         # exposes 2000-char stripped output to later steps
  expect: "SHELL"              # step fails when the capture lacks this text
```

Rules that break chains:
- First token of `run` matching a live shell verb (assign, lazynmap, atomic_exploit,
  c2_server, c2_deploy, c2_loot, apt_playbook, attack_plan, atomic_emulate,
  create_session_json, lazycreds, hydra, nuclei, gobuster, ...) executes through cmd2;
  anything else runs as a raw safe-subprocess shell line. Pipes work; keep each line
  one pipeline.
- Single braces only. `{{` never validates (`render_text_token_braces`).
- Evidence fields are optional (evidence, evidence_sha256, required_fields,
  benign_alternatives, budget, depends_on) — hunting verdicts only apply when set.
- Validate dry: `apt_chain <name> <target> --dry-run`.

## File 3 — exploits/<id>.yaml

Schema v1 consumed by modules/atomic_exploit_bridge.py. Services/products/versions
are lowercased substrings matched against sessions/scan_<target> nmap results.

```yaml
id: generic_<vector>           # == filename
mitre_id: T1190
cve: ''                        # '' when the vector has no CVE
title: One-line what it proves
severity: critical|high|medium|low
confidence: 0.0-1.0            # >0.7 requires a proven lab run
platforms: [linux]
services: [redis]
products: [redis]
versions: []
requires_binaries: [redis-cli, curl]
commands:                      # ordered; first SHELL signal stops the chain
- run: printf 'id\n' | nc -w 8 {rhost} {port}
  timeout: 15                  # 5-600
shell_indicators: [uid=0]      # merged with engine defaults
enabled: true
```

Tokens: `{rhost}` target, `{lhost}` attacker, `{lport}` callback, `{port}` resolved
service port. Optional `exec:` block (trigger/shell_port/probe/timeout) turns the
exploit into a multiplexed session usable by emulation; without it the exploit can
sweep but never emulate. Confidence above 0.7 without a proven run is a violation of
the no-guessing rule.

Product-matching lessons that cost a debug round:

- `match_score` (modules/atomic_exploit/ranking.py) filters by `products` BEFORE the
  service token match: every declared product must appear in the scan combo string.
  nmap product strings do NOT contain vendor words like `windows`, `activedirectory`
  or `winbox` — a spec with `products: [windows]` matches almost nothing. When the
  service name is the real targeting signal, set `products: []` and `versions: []`
  and let `services` + `platforms` do the work (the `win_*` relay/CVE family works
  this way).
- `rank()` reads the nmap-XML row key `service["name"]` (the XML `name=` attribute),
  not `service["service"]`. Test inputs must use `{"name": ..., "port": ...}` or the
  sweep silently returns product-only matches.
- `services: [all]` bypasses the service-name check (matches any service) — use it
  only for agent-based probes (winbox-agent) and posture specs; the platform filter
  still applies.
- A plain YAML scalar must not contain `: ` (breaks the parser into a dict). In
  inline python writers, build dict literals with `dict(k=v)`, never `{'k': v}`.

## Gym wiring (index + per-vector chains)

A gym vector is three files, never one:

1. `exploits/<id>.yaml` — the technique spec (File 3).
2. `chains/gym_<gym>_<vector>.yaml` — a six-line chain that `extends:` the gym base
   (`gym_winbox_chain`, `gym_ad_lab_chain`, ...) and only pins `defaults:`
   `{exploit, vuln, port}` plus `tags:`. The base provides vm-up/scan/bridge steps.
3. One `- id:` row in `playbooks/gym_<gym>.yaml` under `vulnerabilities:` binding
   `exploit:` and `chain:` to those ids.

Tags decide when the autonomous loop proposes the chain — they are a vocabulary, not
free text:

- Service tokens copied from the nmap name (`smb`, `ldap`, `winrm`, `rdp`,
  `https`, `kerberos-sec`): a chain only scores when a discovered service matches,
  with aliases (`microsoft-ds` -> smb, `kerberos-sec`/`ldap` -> ad).
- Phase-affinity tokens so a phase wants it: `cred` wants `{credentials, ad, creds}`,
  `lateral` wants `{ad, lateral, smb, winbox}`, `exploit` wants
  `{web, http, exploit, ad}`, `postexp` wants `{persistence, exfil, apt}`.
- `gym` + platform token always.

Check the surfacing, not just the load:

```bash
python3 - <<'EOF'
from modules.chain_registry import load_all
from modules.chain_match import best_chain
from modules.atomic_exploit import ranking
print(best_chain(phase="exploit", os_hint="windows", services=["ldap","kerberos-sec"]))
print(best_chain(phase="lateral", os_hint="windows", services=["ms-wbt-server","rdp"]))
svcs = [{"address":"1","port":"445","name":"microsoft-ds","product":"Samba","version":"4.13"}]
ids = [r["id"] for r in ranking.rank(svcs, exploits_dir="exploits", os_hint="windows")]
print([i for i in ids if i.startswith("win_")])
EOF
```

Windows-gym count contracts: `tests/test_winbox_gym.py` hard-codes the catalogue
size in `test_summary_shape` (`summary()["vulnerabilities"]`) and
`test_run_matrix_dry_run` (`len(result["runs"])`) — update both numbers when the
index grows. `tests/test_ad_lab_gym.py` checks `len(VECTOR_IDS)` — append the new
ids to that tuple. `winbox_gym.validate_matrix()` must stay `[]`.

Observational gyms (VoidBox) ingest exports and index entries declare
`evidence_keys`; the scoreboard invariant `captured == total` means every index
entry MUST be capturable from the export evidence. A posture/probe vector without
`evidence_keys` is kept as exploit + chain only — never indexed, or the invariant
breaks (this cost a debug round).

AD-lab reality check: the Samba DC does not exhibit Windows CVEs. Windows-component
probe specs (LDAP/Schannel/srvnet/Kerberos 2026 family) belong to the WinBox gym
only; the ad-lab index takes cred-less AD vectors (relay/coerce/roast/spray) whose
binaries genuinely target Samba.

## Other wiring surfaces (one contract each)

| Surface | File | Lesson |
|---------|------|--------|
| Loop verb surface | `config/verbs.yaml` via `modules.verb_catalog.set_enabled(name, True)` | 1002 verbs ship off; enable curated killchain verbs in bulk, run `tests/test_verb_catalog.py` after. |
| EDR catalogue | `edrs/<name>.yaml` | Zero-code: `name, agent_url, agent_installer, install_cmd, service, verify_cmd, uninstall_cmd` required; only `{manager_host}` placeholder; trial tokens are pasted into `install_cmd` by the operator (secrets never travel as payload keys). Check with `modules.edr_catalog.load_catalog()`. |
| Loop selector | `modules/selection/<name>.py` + one entry in `modules/selection/registry.py` cascade | Proposed commands must take NO positional free args: the loop appends text verbatim after `execute_command` and argparse scripts reject it — bind target/domain via payload keys inside the addon instead. Progression patterns off `ctx.exclude` taken-verbs (bloodhound -> horuseye -> horuseye_diff). Verify with `propose_next(SelectionContext(...))`. |
| Handoff guidance | `modules/lazy_handoff.py` fallback branch | Delivery alternatives for non-lab Windows targets are one `tlog` line in the not-the-lab-VM branch, referencing the exploit id. |
| Builtin payload key | 4 places | `params/extended.yaml`, `core/payload_schema.py` `_spec(...)`, `lazyc2/addon_creator.py` `payload_placeholders`, `skills/lazyaddon-creator/SKILL.md` key list — all four or `test_placeholder_coverage` fails. |

## One-shot self-check (run before declaring done)

```bash
python3 -c "from modules.apt_playbooks import AptPlaybookEngine; e=AptPlaybookEngine(); print(bool(e.get('<slug>')))"
python3 -c "from modules.chain_registry import validate_chain, CHAINS_DIR; import yaml, sys; \
  data=yaml.safe_load(open(CHAINS_DIR/'<name>.yaml')); print(validate_chain(data, filename='<name>', chains_dir=CHAINS_DIR))"
python3 modules/atomic_exploit_bridge.py validate
python3 -m pytest tests/test_placeholder_coverage.py -q
```

All four must pass. A failing chain file never loads: the loop silently loses the
path; the bridge refuses the exploit; the playbook engine warns and skips the file.
Do not paper over schema errors with defaults — fix the YAML. Then run the gym
wiring checks above and the count-contract tests
(`test_winbox_gym.py`, `test_ad_lab_gym.py`, `test_chain_registry.py`).

## Completion contract

- Every new adversary gets both the playbook and its `defaults.playbook` chain
  (six-line `extends: apt_chain` file), so `apt_chain apt_<slug> <target>` works.
- Every new exploit declares only services/products the box truly exposes.
- Every new CTF chain declares `continue_on_error` on soft steps and `retries`
  where the target is noisy, plus an explicit `vars:` wordlist when content
  discovery is included (never embed lists inline).
- Artifacts land in `sessions/`; nothing writes to payload.json here.
