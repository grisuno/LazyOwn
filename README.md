# LazyOwn RedTeam Framework v0.5.5

[![stars](https://img.shields.io/github/stars/grisuno/LazyOwn?style=social)](https://github.com/grisuno/LazyOwn/stargazers)
[![release](https://img.shields.io/github/v/release/grisuno/LazyOwn?include_prereleases&logo=github)](https://github.com/grisuno/LazyOwn/releases)
[![docker](https://img.shields.io/badge/docker-ghcr.io%2Fgrisuno%2Flazyown-blue?logo=docker)](https://github.com/grisuno/LazyOwn/pkgs/container/lazyown)
[![ci](https://github.com/grisuno/LazyOwn/actions/workflows/ci.yml/badge.svg)](https://github.com/grisuno/LazyOwn/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)

<p align="center">
  <img src="docs/images/readme/lazyown-logo.png" alt="LazyOwn RedTeam Framework logo" width="320">
  <img src="docs/images/readme/animegirl-red.png" alt="LazyOwn red team anime artwork" width="640">
</p>

LazyOwn is an authorized red-team framework and purple-team validation lab:
operator CLI and C2, AI-assisted autonomy under explicit contracts, defensive
detection artifacts, repeatable gyms and an evidence-first EDR measurement
oracle. It is for authorized penetration tests, isolated labs and assets you
own or have written permission to test.

This page describes **v0.5.5**. Counts and capability claims are checked
against source and tests in this repository; the expansion of each claim is
in [`docs/capability-matrix.md`](docs/capability-matrix.md) and security
status is in [`docs/security-posture.md`](docs/security-posture.md).

## Start here

| Try in 60 seconds | Golden path | Autonomous loop |
|---|---|---|
| `docker run -it ghcr.io/grisuno/lazyown:latest` | `ping > lazynmap > auto_populate > facts_show > recommend_next` | `auto_loop --target 10.10.11.5` |

```bash
curl -fsSL https://raw.githubusercontent.com/grisuno/LazyOwn/main/bootstrap.sh -o /tmp/bootstrap.sh \
  && bash /tmp/bootstrap.sh
```

Or from a checkout:

```bash
git clone https://github.com/grisuno/LazyOwn.git && cd LazyOwn
bash install.sh
./run
```

Guides: [`TUTORIAL_5_MINUTES.md`](TUTORIAL_5_MINUTES.md),
[`QUICKSTART.md`](QUICKSTART.md), [`ESSENTIALS.md`](ESSENTIALS.md) and
[`docs/examples/htb-lame-walkthrough.md`](docs/examples/htb-lame-walkthrough.md).
The 18-command path is the recommended operating surface before reaching for
the full catalogue.

## Flask C2 evidence

Screenshots of the Flask C2 surface captured by
`scripts/capture_flask_evidence.py` with a dedicated isolated evidence-only
operator account (the real `users.json` is never modified). Deployment
regressions such as blank pages, login redirects or server errors are caught
by `pytest tests/test_flask_evidence.py`; the complete gallery of every
captured endpoint is in
[`docs/flask-endpoints-evidence.md`](docs/flask-endpoints-evidence.md).

| Operator dashboard | Beacon creator | Loop console |
|---|---|---|
| ![Operator dashboard](docs/evidence/flask/000_root.jpg) | ![Beacon creator](docs/evidence/flask/112_beacons.jpg) | ![Loop console](docs/evidence/flask/149_loop.jpg) |

## Capability matrix (v0.5.5)

| Area | Shipped surface in this version | Evidence |
|---|---|---|
| Operator CLI | 1178 CLI commands and 130 aliases in the shell; 18-command golden path in `ESSENTIALS.md` | `cli/command_index.json`, [`tests/test_command_registration.py`](tests/test_command_registration.py), [`tests/test_command_namespace_uniqueness.py`](tests/test_command_namespace_uniqueness.py) |
| MCP for agents | 839 MCP tools with curated, registry and generated dispatch | `skills/lazyown_mcp.py`, `skills/mcp_tools/`, [`tests/test_mcp_tools_registry.py`](tests/test_mcp_tools_registry.py), [`tests/test_mcp_dispatch.py`](tests/test_mcp_dispatch.py) |
| Addons and tools | 278 YAML addons, 26 Lua plugins and 58 plugin files; capability proofs for discovery | `lazyaddons/`, `plugins/`, `modules/capability_manifest.py`, [`tests/test_capability_manifest.py`](tests/test_capability_manifest.py) |
| C2 and beacons | Multi-operator Flask C2, tasking/redelivery, phishing engine and Linux/Windows/macOS beacon paths | `lazyc2/`, `modules/beacon_loop.py`, [`tests/test_c2_beacons_blueprint.py`](tests/test_c2_beacons_blueprint.py), [`tests/test_beacons_store.py`](tests/test_beacons_store.py) |
| Linux BOF delivery | ELF BOF staging/delivery with source-compatible `datap` contract; loader provenance is documented in the capability matrix | `modules/bof_delivery.py`, `bofs/`, [`tests/test_bof_delivery.py`](tests/test_bof_delivery.py), [`docs/capability-matrix.md`](docs/capability-matrix.md) |
| Detection kit | 6 Sigma rules, 6 Suricata rules and a MISP event for the LazyOwn C2/beacon surface | [`detection_kit/README.md`](detection_kit/README.md), `detection_kit/`, [`tests/test_detection_kit.py`](tests/test_detection_kit.py) |
| Gyms and labs | Metasploitable 2, AD training lab, WinBox and Linux EDR Docker gyms with setup/reset flows | [`docs/metasploitable-gym.md`](docs/metasploitable-gym.md), [`docs/lab-gym-toolkit.md`](docs/lab-gym-toolkit.md), [`docs/whitewraith-edr-lab.md`](docs/whitewraith-edr-lab.md), [`tests/test_metasploitable_gym.py`](tests/test_metasploitable_gym.py), [`tests/test_winbox_gym.py`](tests/test_winbox_gym.py) |
| Purple measurement | 31 EDR profiles (17 Windows, 14 Linux), fail-closed mutation oracle and published coverage matrix | [`edrs/README.md`](edrs/README.md), `modules/beacon_mutation/oracle.py`, [`tests/test_beacon_mutation.py`](tests/test_beacon_mutation.py), [`docs/edr-coverage-matrix.md`](docs/edr-coverage-matrix.md) |
| Autonomy contracts | Scope guard, human approval gates, TLA+ protocol models, token budgets and dwell-aware verdicts | `cli/scope_guard.py`, `modules/chain_approval.py`, `tla/`, [`docs/operator-safeguards.md`](docs/operator-safeguards.md), [`tests/test_scope_guard.py`](tests/test_scope_guard.py), [`tests/test_chain_approval_c2.py`](tests/test_chain_approval_c2.py) |
| Release evidence | SBOM generation, keyless cosign signing workflow, claim lint, doc-stat sync and surface freeze | `scripts/generate_sbom.py`, `.github/workflows/publish-pypi.yml`, `scripts/check_claims.py`, `scripts/sync_doc_stats.py`, `scripts/check_freeze.py` |

Full inventory, including catalogue versus native states and detection
artifacts: [`docs/capability-matrix.md`](docs/capability-matrix.md).

## Platform security before capability

Security and evidence gates ship with the framework, not as a later label:

- **Vulnerability disclosure:** formal policy, scope, safe harbor and
  coordinated timelines in [`SECURITY.md`](SECURITY.md).
- **Release gates:** claim lint, capability-matrix contract, doc-count sync,
  surface freeze and top-tier hygiene run before release publication in
  `.github/workflows/publish-pypi.yml`.
- **Artifact provenance:** `scripts/generate_sbom.py` emits a CycloneDX SBOM;
  the release workflow signs wheel, sdist and SBOM with keyless cosign.
- **Surface freeze:** `scripts/freeze_baseline.json` and
  `scripts/check_freeze.py` freeze the v0.5.5 surface. New breadth belongs in
  reviewed addons and measurement data; the CLI count is not an open-ended
  growth target.
- **Operator safety:** scope guard and human approval for destructive or
  scope-adjacent actions. See [`docs/operator-safeguards.md`](docs/operator-safeguards.md).
- **Honest gaps:** reproducible external implant toolchain, third-party audit
  and MCP group-level authorization are tracked as explicit release gates in
  [`docs/security-posture.md`](docs/security-posture.md). They are not hidden
  behind capability claims.

The capability-claim lint is a release gate:

```bash
python3 scripts/check_claims.py README.md COMPARISON.md --matrix docs/capability-matrix.md
python3 scripts/sync_doc_stats.py --check
python3 scripts/check_freeze.py
```

## Purple-team validation lab

The lab exists to measure detection coverage across sensor, version, policy
and connectivity, not to sell an evasion scoreboard. A clean result is
meaningful only for the recorded configuration.

- **Detection kit:** defensive Sigma, Suricata and MISP artifacts for the C2
  and beacon surface. Build a release bundle with
  `python detection_kit/build_kit.py <version>` and see
  [`detection_kit/README.md`](detection_kit/README.md).
- **Gyms:** Metasploitable 2 for end-to-end chain practice, AD training lab
  for identity paths, WinBox for Windows handoff/EDR work, and Linux EDR
  Docker gyms for sensor experiments. Start with `lab start metasploitable`
  or `gym start <scenario>`; see [`docs/lab-gym-toolkit.md`](docs/lab-gym-toolkit.md).
- **EDR measurement:** profiles in `edrs/` declare install, health, raw
  telemetry, canary, ground-truth and matrix fields. The oracle requires a
  positive control, live telemetry, dwell time, independent ground truth and
  four-state classification (`blocked`, `alerted`, `telemetry_only`, `absent`);
  missing telemetry fails closed as `inconclusive`. Rows are separated into
  `catalogue`, `baseline_exploratory` and `oracle_measured`, and outputs are
  lab-only (`oracle_scope: lab_only`): mutation does not change technique
  invariant detections, telemetry is retained without an alert, and the
  oracle has feedback only inside the controlled lab.

```bash
edr list
edr machines
edr start <profile> <machine>
beacon_mutate matrix [run_id] [--summary] [--markdown] [--published]
```

Published rows and configuration caveats:
[`docs/edr-coverage-matrix.md`](docs/edr-coverage-matrix.md). Contract:
[`docs/beacon-mutation.md`](docs/beacon-mutation.md).

## Autonomy under contract

Autonomous features are bounded by models and operator controls:

- **TLA+ source of truth:** beacon lifecycle, loop leases, chain approval and
  token budget models with TLC configs in [`tla/README.md`](tla/README.md).
- **Approval:** confirm/scope-adjacent steps route through
  [`modules/chain_approval.py`](modules/chain_approval.py); tests in
  [`tests/test_chain_approval_c2.py`](tests/test_chain_approval_c2.py).
- **Scope:** every offensive command can enforce the authorized scope via
  `cli/scope_guard.py`; see [`docs/operator-safeguards.md`](docs/operator-safeguards.md).
- **Evidence:** oracle verdicts account for dwell time, positive controls and
  independent ground truth; see [`docs/beacon-mutation.md`](docs/beacon-mutation.md)
  and [`docs/whitewraith-edr-lab.md`](docs/whitewraith-edr-lab.md).

Example loop commands:

```bash
auto_loop --target 10.10.10.5 --rounds 6 "gain initial access"
lazy_loop --profile gym --target 172.17.0.2 "root the gym"
apt_chain apt_generic 10.10.10.5 --dry-run
```

Contracts and operator guidance: [`docs/autonomous-loop.md`](docs/autonomous-loop.md).

## MCP and agent usage

Register the server with `bash scripts/setup_hermes_mcp.sh`, then restart the
agent or reload MCP tools. Setup for Claude Code, Hermes, OpenCode and
environment variables: [`docs/mcp-setup.md`](docs/mcp-setup.md). Tool behavior
is guarded by the per-tool permission gate and audit in
`skills/lazyown_permissions.py`; group-level authorization is a documented
next gate in [`docs/security-posture.md`](docs/security-posture.md).

## Documentation

| Document | Contents |
|---|---|
| [`ESSENTIALS.md`](ESSENTIALS.md) | The 18-command operating path |
| [`COMPARISON.md`](COMPARISON.md) | Evidence-linked comparison with peer frameworks |
| [`docs/capability-matrix.md`](docs/capability-matrix.md) | Native, catalogue, spec and external capability inventory |
| [`docs/security-posture.md`](docs/security-posture.md) | Shipped security controls and explicit gaps |
| [`SECURITY.md`](SECURITY.md) | Vulnerability Disclosure Policy and supported versions |
| [`docs/edr-coverage-matrix.md`](docs/edr-coverage-matrix.md) | Measured EDR coverage rows and limits |
| [`detection_kit/README.md`](detection_kit/README.md) | Sigma, Suricata and MISP defensive kit |
| [`docs/beacon-mutation.md`](docs/beacon-mutation.md) | Beacon mutation, oracle gates, Blister sequence |
| [`docs/whitewraith-edr-lab.md`](docs/whitewraith-edr-lab.md) | WhiteWraith profiles and Linux EDR evaluation |
| [`docs/lab-gym-toolkit.md`](docs/lab-gym-toolkit.md) | AD lab, WinBox, gym auto-chain and lab tooling |
| [`docs/metasploitable-gym.md`](docs/metasploitable-gym.md) | Metasploitable 2 gym and verified vectors |
| [`docs/autonomous-loop.md`](docs/autonomous-loop.md) | Loop pipeline, observability, teardown and retry |
| [`docs/beaconing.md`](docs/beaconing.md) | Unified LazyBeacon/2 protocol, beacon catalogue and creation |
| [`tla/README.md`](tla/README.md) | TLA+ models and model-checking results |
| [`COMMANDS.md`](COMMANDS.md) | Generated command reference |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history |

The generated command and API references are `COMMANDS.md`, `UTILS.md`,
`KNOWLEDGE_BASE.md` and `skills/lazyown.md`; the README intentionally keeps
only the front-page navigation and evidence links. The original launch demo
GIF is kept out of the tracked tree at `assets/demo/golden-path.gif`.

## License

LazyOwn is free software under the `AGPL-NOAI-1.0` terms: GNU Affero General
Public License v3 (AGPL-3.0) plus the excluded-party and reserved-rights
terms in Part I of [`LICENSE`](LICENSE) (no Anthropic, OpenAI, Google or xAI
use; the AGPLv3 otherwise remains in force for every other licensee).
Commercial use is allowed under those terms, including the network-use
source-disclosure obligation. Comes with ABSOLUTELY NO WARRANTY.

## Credits

Thanks to the researchers and communities who reviewed, tested or indexed
LazyOwn, including HackTricks, KitPloit, Spook.news, offensive.agency,
intel.cybersecurityit.com.br, Vulners, EQSTLab, mcpharbor.app and the
pwntomate and Sicat authors. Full credit notes and release history live in
[`CHANGELOG.md`](CHANGELOG.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md).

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
- **[readmenator_audit.sarif](./readmenator_audit.sarif)** -- SARIF v2.1.0 audit (when security scan is on)

Cache (`.readmenator_cache/`), packaged agent skills (`.claude/skills/`), and the
GitHub wiki mirror are also produced on `run`/`--rebuild`.

AI agents: Read `readmenator-wiki/index.md` first for the big picture, then `readmenator-agent/INDEX.md` for grep-friendly lookup.
Developers: Read `KNOWLEDGE_BASE.md` for full architecture reference, open `readmenator-maps/index.html` for the visual gallery.
<!-- /readmenator-kb-link -->

<!-- deploynator-footer -->

---

Deployed with [deploynator](https://github.com/grisuno/deploynator)

<!-- /deploynator-footer -->

<!-- testme-footer -->

---

Tested with [TestMe](https://github.com/grisuno/testme)

<!-- /testme-footer -->
