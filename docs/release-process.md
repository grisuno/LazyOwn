# Release process

One version source, one tag shape, required gates before merge.

## Versioning (single source of truth)

`version.json` is the only version source. `pyproject.toml` mirrors it for
packaging and `README.md` cites it in the header; `DEPLOY.sh` increments it
and tags releases.

Verify parity any time:

```bash
python3 scripts/check_version_parity.py
```

The check runs in `docs-drift.yml` on every push to `dev` and every PR that
touches the version-bearing files.

## Tag shape

Canonical releases are plain `X.Y.Z` tags (optionally `vX.Y.Z`). The legacy
lineages (`release/*`, `vvrelease/*`, `vvvrelease/*`) are historical and
**must not** receive new tags: `DEPLOY.sh` only considers canonical tags
when computing the next version.

If a legacy tag points *ahead* of the canonical version, the parity check
fails: that is the ambiguity that broke `git describe` before.

## Required gates before merge

Branch protection on `main` and `pp` must require these checks (configure
once in the GitHub UI or with `gh api`; settings are not versioned, the
procedure is):

| Check | Workflow | What it protects |
|---|---|---|
| `test` | `test.yml` | Full suite + coverage ratchet |
| `version check` | `audit.yml` | `version.json` == `pyproject.toml` |
| `drift` | `docs-drift.yml` | command index, COMMANDS/UTILS docs, version parity |
| `lint` | `lint.yml` | ruff/format |
| `secret scan` | `security.yml` / `audit.yml` | detect-secrets |
| `claims` | `ci.yml` / `publish-pypi.yml` | README and COMPARISON claims backed by evidence; capability matrix paths/contract |
| `doc stats` | `ci.yml` / `publish-pypi.yml` | command, MCP tool, alias, addon and plugin counts match source |
| `freeze` | `publish-pypi.yml` | command surface stays at the committed baseline; growth needs review |
| `sbom + cosign` | `publish-pypi.yml` | CycloneDX SBOM and keyless signed wheel/sdist/SBOM artifacts |

Rule: no direct pushes to `main`/`pp` (the chisel incident: binaries pushed
past a gitignored YAML contract). Catalogue YAML is protected by
`tests/test_gitignore_contract.py`, which fails when `.gitignore` swallows a
tracked-source extension.

Release publication is gated by `scripts/check_claims.py`,
`scripts/sync_doc_stats.py --check`, `scripts/check_freeze.py` and
`scripts/top_tier_check.py` in `publish-pypi.yml`. The workflow also writes
`dist/sbom.cdx.json` and keyless `cosign` bundles for the wheel, sdist and
SBOM. Security gaps and remaining release gates are tracked in
[`docs/security-posture.md`](security-posture.md).

## Coverage ratchet

`.coverage-floor` holds the enforced minimum; `test.yml` passes it to
`--cov-fail-under` and `scripts/cov_ratchet.py --update` raises it from the
measured total. The floor never decreases: a PR that lowers coverage fails
CI.

To raise it after a coverage improvement:

```bash
pytest ... --cov-report=json:coverage.json
python3 scripts/cov_ratchet.py --update   # writes .coverage-floor
git add .coverage-floor
```
