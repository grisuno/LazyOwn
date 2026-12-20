# LazyOwn vs Other Open-Source Red Team Frameworks

Honest side-by-side comparison for LazyOwn v0.5.4. Updated 2026-12-20.

This table distinguishes framework strengths from measured detection coverage.
Numbers are synchronized from source with `scripts/sync_doc_stats.py --check`
and claim wording is checked with `scripts/check_claims.py`. If a row is
inaccurate, open an issue with the evidence; we prefer correcting a tick to
misleading an operator.

## At a glance

| Capability | LazyOwn | Sliver | Havoc | Mythic | Empire 5.x | Caldera | Metasploit |
|---|:-:|:-:|:-:|:-:|:-:|:-:|:-:|
| Active OSS development | yes | yes | yes | yes | yes | yes | yes |
| License | AGPL-3.0 | GPLv3 | GPLv3 | BSD-3 | BSD-3 | Apache-2 | BSD-3 |
| Single-binary install path | yes | yes | partial | container only | yes | partial | yes |
| Operator CLI (interactive) | yes (cmd2) | yes | partial | partial | yes | no (web) | yes |
| Operator web UI | yes (Flask) | no | yes (Qt) | yes (React) | yes (Starkiller) | yes | no |
| Multi-operator collaboration | yes (SSE + locks) | yes (multiplayer) | yes | yes | partial | yes | no (msfrpcd) |
| Windows beacon (in-memory) | yes (Go + C) | yes | yes (Demon) | yes (many) | yes | yes (sandcat) | yes |
| Linux beacon | yes (Go + C) | yes | partial | yes | yes (Starkiller) | yes (sandcat) | yes |
| macOS beacon | yes (Go) | yes | no | yes | partial | yes | yes |
| Linux BOF support | yes (ELF dlopen via external loader) | no | no | no | no | no | no |
| Windows BOF support | partial (via beacon addon) | yes (COFF loader) | yes | yes (apollo, athena) | partial | no | no |
| YARA rules marketplace | yes (built-in + community) | no | no | no | no | no | no |
| Nuclei template marketplace | yes (500+ templates) | no | no | no | no | no | no |
| Malleable C2 HTTP profile | yes | yes | yes | yes (via containers) | partial | partial | yes (advanced) |
| DNS C2 | yes (built-in resolver) | yes | partial | yes | yes | no | yes |
| TLS / mTLS | yes (self-signed + mTLS-ready) | yes | yes | yes | yes | partial | yes |
| Built-in phishing engine | yes (templates + SMTP + tracker) | no | no | no | partial | no | no (msfvenom only) |
| Recon / scanning suite bundled | yes (nmap, gobuster, ffuf, enum4linux, responder, etc.) | no | no | no | partial | no | partial |
| MITRE ATT&CK adversary emulation | yes (`playbooks/apt_*.yaml`) | no | no | partial | no | yes (primary use case) | partial |
| Automated kill-chain loop | yes (`autonomous_daemon`) | no | no | no | no | yes (operations) | no |
| LLM-assisted operator (built-in) | yes (Groq, Ollama, Claude via MCP) | no | no | no | no | no | no |
| Multi-agent AI (hive-mind / MoE) | yes (SWAN + hive_mind) | no | no | no | no | no | no |
| MCP server for Claude / agents | yes (839 tools) | no | no | no | no | no | no |
| Knowledge graph navigation | yes (`graphify-out/`) | no | no | no | no | no | no |
| Knowledge bases (GTFOBins, LOLBas, ATT&CK) | yes (parquet) | no | no | no | no | partial | yes (modules db) |
| Plugin system | yes (YAML addons + Lua + .tool) | yes (armory + extensions) | yes (modules) | yes (containers) | yes (modules) | yes (plugins) | yes (modules) |
| Reporting (auto-generated) | yes (Markdown + DOCX + executive JSON) | no | no | no | no | yes | partial |
| Deception assets for authorized labs | yes (decoy API, tarpit maze, honeytokens) | no | no | no | no | no | no |
| Container image (official) | yes (`lazyown-docker/`) | yes | yes | yes (compose) | yes | yes | yes |
| Active campaign state on disk | yes (`sessions/`) | yes | yes | yes | yes | yes | yes (db) |
| Free for commercial use | yes (AGPL-3.0 with network-source obligations) | yes | yes | yes | yes | yes | yes (community) |

Legend: yes = first-class, partial = present but limited or experimental,
no = not implemented.

## Where LazyOwn is strong

**Linux BOF delivery and full-chain workflow.** LazyOwn stages a native
Linux BOF delivery path alongside Windows beacon support, with the loader
provenance documented honestly in `docs/capability-matrix.md`. The operator
gets recon, exploitation, C2, AD, reporting and an audit trail from one
install instead of stitching four projects together.

**Measurement as a first-class workflow.** Attribution and coverage are often
guessed. LazyOwn ships a detection kit, lab gyms and a fail-closed EDR
oracle with mandatory positive controls, telemetry liveness checks, dwell
time, independent ground truth and a published coverage matrix. Rows are
scoped to recorded sensor/version/policy/connectivity/runtime configurations
and measurable attempts, never a universal evasion claim. The lab is a
blue-team measurement instrument, not an exemption from detection.

**Autonomy under contract.** The autonomous loop is bounded by scope checks,
human approval for gated actions, TLA+ models for tasking, leases, approval
and token budgets, and an evidence-first verdict model. LLM assistance is
optional; local and deterministic paths remain available.

**Documentation with gates.** Claims are backed by source links and tests.
Counts are measured from the code, the command surface is frozen at a
committed baseline, and capability honesty is enforced by
`scripts/check_claims.py` in CI and release publication.

Evidence for the claims above: [`docs/capability-matrix.md`](docs/capability-matrix.md),
[`docs/security-posture.md`](docs/security-posture.md),
[`detection_kit/README.md`](detection_kit/README.md),
[`docs/edr-coverage-matrix.md`](docs/edr-coverage-matrix.md), and
[`tla/README.md`](tla/README.md). Source counts live in
`cli/command_index.json` and are measured by `scripts/sync_doc_stats.py`.
The MCP server exposes 839 tools (`skills/lazyown_mcp.py`).

## Where the alternatives are stronger

**Sliver.** More mature implant ecosystem on Windows. Its COFF loader for
Windows BOFs is battle-tested, and cross-compilation workflows are smoother.
For a Windows-only engagement that does not need AI orchestration or a
measurement lab, Sliver is a strong default.

**Havoc.** Best-in-class operator desktop UI. The Demon agent has excellent
Windows tradecraft. If your team values a polished native GUI over a web
dashboard plus CLI, Havoc is the better visual experience.

**Mythic.** Containerised payload architecture lets you mix language-agnostic
agents (Apollo, Athena, Poseidon, Medusa). If you need to swap implants per
target environment, Mythic's model is more flexible than LazyOwn's
single-beacon-family approach.

**Caldera.** MITRE-funded and designed around adversary emulation as the
primary use case. If your engagement is purple-team or detection validation
rather than penetration testing, Caldera's operation/adversary abstractions
map directly to that workflow.

**Metasploit.** Largest exploit module library and the deepest history of
hardening. If you need an exploit for a specific CVE today, Metasploit is
still the fastest path.

**Empire 5.x.** Most polished PowerShell tradecraft for legacy Windows
estates. If your scope is heavily AD-focused on Windows-only targets,
Empire's modules remain very strong.

## When not to pick LazyOwn

- **You need a stable Cobalt-Strike-shaped Windows engagement and nothing
  else.** Sliver or Havoc will feel more familiar.
- **You require FedRAMP/government certification.** No OSS C2 in this table
  qualifies; you need a commercial product and its assessment package.
- **You operate without internet access and cannot use a hosted LLM.** Local
  Ollama and deterministic paths are supported, but the full LLM experience
  assumes an API or local model.
- **You want a desktop GUI as the primary interface.** `lazygui/` and the
  Textual TUI exist, but Havoc's Qt UI is more polished today.
- **You need a compliance certification or third-party audit today.**
  LazyOwn publishes an SBOM, signed release artifacts and an honest security
  posture, but an independent audit is still on the roadmap.

## Roadmap to close known gaps

Tracked in GitHub issues, summarised here:

- Hermetic reproducible builds including the external implant/BOF toolchain.
- Third-party security audit and published report.
- MCP authorization policies by tool group (per-tool rules already exist).
- Operator verification guide for cosign release bundles.
- More published EDR coverage rows across Windows, Linux, versions and
  cloud/local policies.
- Plugin marketplace index and community detection-rule pipeline.

## How we keep this honest

Every claim in the capability matrix and README has a linked source or test.
`scripts/check_claims.py` fails CI and the release gate on unbacked
superlatives or stale capability paths. `scripts/sync_doc_stats.py --check`
fails on count drift, and `scripts/check_freeze.py` prevents unreviewed
command-surface growth. If you find a contradiction, open an issue with the
evidence.

## License clarification

LazyOwn is licensed under **AGPL-3.0**, not GPLv3. Commercial use is allowed
under AGPL-3.0 terms, including the network-use source-disclosure obligation.
Review the license with counsel for your deployment model; the license text in
[`LICENSE`](LICENSE) controls.
