# LazyOwn RedTeam Framework v0.5.4

[![stars](https://img.shields.io/github/stars/grisuno/LazyOwn?style=social)](https://github.com/grisuno/LazyOwn/stargazers)
[![release](https://img.shields.io/github/v/release/grisuno/LazyOwn?include_prereleases&logo=github)](https://github.com/grisuno/LazyOwn/releases)
[![docker](https://img.shields.io/badge/docker-ghcr.io%2Fgrisuno%2Flazyown-blue?logo=docker)](https://github.com/grisuno/LazyOwn/pkgs/container/lazyown)
[![ci](https://github.com/grisuno/LazyOwn/actions/workflows/ci.yml/badge.svg)](https://github.com/grisuno/LazyOwn/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)

LazyOwn is an authorized red-team framework and purple-team validation lab:
operator CLI and C2, AI-assisted autonomy under explicit contracts, defensive
detection artifacts, repeatable gyms and an evidence-first EDR measurement
oracle. It is for authorized penetration tests, isolated labs and assets you
own or have written permission to test.

This page describes **v0.5.4**. Counts and capability claims are checked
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

## Capability matrix (v0.5.4)

| Area | Shipped surface in this version | Evidence |
|---|---|---|
| Operator CLI | 1153 CLI commands and 130 aliases in the shell; 18-command golden path in `ESSENTIALS.md` | `cli/command_index.json`, [`tests/test_command_registration.py`](tests/test_command_registration.py), [`tests/test_command_namespace_uniqueness.py`](tests/test_command_namespace_uniqueness.py) |
| MCP for agents | 839 MCP tools with curated, registry and generated dispatch | `skills/lazyown_mcp.py`, `skills/mcp_tools/`, [`tests/test_mcp_tools_registry.py`](tests/test_mcp_tools_registry.py), [`tests/test_mcp_dispatch.py`](tests/test_mcp_dispatch.py) |
| Addons and tools | 270 YAML addons, 26 Lua plugins and 58 plugin files; capability proofs for discovery | `lazyaddons/`, `plugins/`, `modules/capability_manifest.py`, [`tests/test_capability_manifest.py`](tests/test_capability_manifest.py) |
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
  `scripts/check_freeze.py` freeze the v0.5.4 surface. New breadth belongs in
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
| [`tla/README.md`](tla/README.md) | TLA+ models and model-checking results |
| [`COMMANDS.md`](COMMANDS.md) | Generated command reference |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history |

The generated command and API references are `COMMANDS.md`, `UTILS.md`,
`KNOWLEDGE_BASE.md` and `skills/lazyown.md`; the README intentionally keeps
only the front-page navigation and evidence links.

## License

LazyOwn is free software under the GNU Affero General Public License v3
(AGPL-3.0). Commercial use is allowed under AGPL-3.0 terms, including the
network-use source-disclosure obligation. See [`LICENSE`](LICENSE). Comes
with ABSOLUTELY NO WARRANTY.

## Credits

Thanks to the researchers and communities who reviewed, tested or indexed
LazyOwn, including HackTricks, KitPloit, Spook.news, offensive.agency,
intel.cybersecurityit.com.br, Vulners, EQSTLab, mcpharbor.app and the
pwntomate and Sicat authors. Full credit notes and release history live in
[`CHANGELOG.md`](CHANGELOG.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md).
