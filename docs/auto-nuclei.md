# auto_nuclei

Context-ranked deterministic Nuclei sweep for one target. The command reads
existing evidence, selects a bounded template set, runs `nuclei -jsonl` and
publishes every finding through the outcome bus.

## Command

```sh
auto_nuclei [target]
```

`target` falls back to `payload.json -> rhost`. The command lives in
`cli/commands/scan.py`; the engine lives in `modules/auto_nuclei.py`.
Missing `nuclei` in `PATH` is a warning, never a hard failure.

## Engine contract

| Type | Purpose |
|------|---------|
| `NucleiContext` | Build service and CVE tokens from the world model, `sessions/scan_<rhost>.nmap.xml` and `ss_cve_context`; reads artefacts only. |
| `SelectedTemplate` | Template id, severity and match score. |
| `AutoNucleiResult` | Selected templates, parsed findings, finding count, artefact path and optional error. |
| `AutoNucleiEngine.available()` / `templates_ready()` | Probe binary and template catalogue. |
| `build_context(target)` | Collect observable evidence without rescanning. |
| `select_templates(context)` | Rank installed templates by service/CVE tokens; cap the winner set. |
| `build_command(...)` | Assemble a list-form `nuclei -jsonl` invocation. |
| `run(target)` | Execute with template-count, rate-limit and wall-clock caps; stage artefacts and publish outcomes. |

## Invariants

- No prompts, no template updates, no network beyond the bound target.
- Every run writes a stable artefact under `sessions/` and reports its path.
- Findings reach the world model, findings ledger and reports through the
  outcome bus, so `auto_loop` and `apt_chain` see the same evidence.
- `--severity` and `--cve` filters belong to `nuclei_marketplace`; the sweep
  itself is evidence-driven.

## Tests

- `tests/test_auto_nuclei.py` (context ranking, command building, caps,
  outcome publication and artefact staging).

Related: [`docs/exploit.md`](exploit.md),
[`docs/autonomous-loop.md`](autonomous-loop.md),
[`docs/operator-safeguards.md`](operator-safeguards.md).
