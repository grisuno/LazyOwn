# Platform security posture

Version: v0.5.5. This page separates shipped controls from planned work. It is
deliberately stricter than a capability page: an item is only listed as
shipped when its code, workflow or test is in this repository.

## Shipped controls

| Control | Evidence | Release use |
|---|---|---|
| Authorization scope guard and audit trail | `cli/scope_guard.py`, `tests/test_scope_guard.py`, `docs/operator-safeguards.md` | Operator safety, scope checks |
| Human approval for confirm/gated steps | `modules/chain_approval.py`, `tests/test_chain_approval_c2.py`, `tla/ChainApproval.tla` | Destructive and scope-adjacent actions |
| Protocol models as source of truth | `tla/README.md`, `tla/BeaconLifecycleAcked.tla`, `tla/LoopLifecycle.tla`, `tla/LeaseFencing.tla`, `tla/BeaconPlanLedger.tla`, `tla/check.sh` | Beacon tasking, loop leases/fencing tokens, queue replay, approval, token budget |
| Fail-closed EDR measurement oracle | `modules/beacon_mutation/oracle.py`, `tests/test_beacon_mutation.py`, `docs/beacon-mutation.md` | Positive control, telemetry liveness, dwell, independent ground truth, matrix |
| Capability claim lint | `scripts/check_claims.py`, `core/claims.py`, `tests/test_capability_honesty.py` | CI and release gate |
| Documentation count sync and surface freeze | `scripts/sync_doc_stats.py`, `scripts/check_freeze.py`, `scripts/freeze_baseline.json` | CI and release gate |
| SBOM generation | `scripts/generate_sbom.py`, `.github/workflows/ci.yml`, `.github/workflows/publish-pypi.yml` | Build/release artifact |
| Keyless artifact signing (cosign) | `.github/workflows/publish-pypi.yml`, [verification guide](#verifying-signed-release-artifacts) | Release workflow and operator verification |
| Secret and dependency scans | `.github/workflows/security.yml`, `.github/workflows/security-scan.yml` | CI/security workflow |
| MCP permission gate and audit | `skills/lazyown_permissions.py`, `skills/lazyown_mcp.py`, `tests/test_permissions_audit_chain.py` | Per-tool allow/deny/ask rules with SHA-256 hash-chained audit log |
| Formal vulnerability disclosure policy | `SECURITY.md` | Private report, safe harbor, coordinated disclosure |
| Detection kit for blue teams | `detection_kit/README.md`, `tests/test_detection_kit.py` | Public defensive artifact |

## Gaps and next release gates

These are priorities, not shipped claims:

1. **Reproducible builds including the external toolchain.** Python
   dependencies are pinned in `requirements.txt` and `uv.lock`, and the SBOM
   records the installed set. The external implant/BOF toolchain under
   `external/.exploit/` is not yet hermetic or byte-for-byte reproducible.
   Next gate: pinned toolchain revisions, recorded compilers/flags and a clean
   rebuild comparison.
2. **Third-party security audit.** Not yet commissioned. Do not describe the
   framework as independently audited until a report is linked here.
3. **MCP authorization by tool group.** Per-tool deny/allow rules and request
   audit exist. Group-level policy (for example read-only recon, C2, exploit,
   administration) is the next layer; until then use explicit per-tool rules
   and `dont_ask` mode for unattended agents.

## Verifying signed release artifacts

`publish-pypi.yml` signs every `dist/*.whl`, `dist/*.tar.gz` and
`dist/sbom.cdx.json` with keyless Sigstore cosign
(`cosign sign-blob --yes --bundle <artifact>.sigstore.json <artifact>`). There
is no long-lived signing key: the signature certificate is bound to the GitHub
Actions OIDC token, and the bundle carries the ephemeral certificate and the
Rekor transparency-log proof. The workflow uploads `dist/` (artifacts plus
their `.sigstore.json` bundles) as the `dist` Actions artifact.

Keyless identity policy:

- OIDC issuer: `https://token.actions.githubusercontent.com`
- Release identity: `https://github.com/grisuno/LazyOwn/.github/workflows/publish-pypi.yml@refs/tags/<release-tag>`
- `workflow_dispatch` runs bind the selected ref in the same workflow
  identity; verify only a tag or commit approved by the release owner.
- Verification must fail unless both the certificate identity and issuer
  match, using the default Sigstore trust root.

Given a downloaded artifact and its bundle, verify the release tag identity:

```bash
VERSION=0.5.5
TAG="v${VERSION}"
ARTIFACT="lazyown-${VERSION}-py3-none-any.whl"
cosign verify-blob \
  --bundle "${ARTIFACT}.sigstore.json" \
  --certificate-identity "https://github.com/grisuno/LazyOwn/.github/workflows/publish-pypi.yml@refs/tags/${TAG}" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  "${ARTIFACT}"
```

Verify the sdist and SBOM the same way by changing `ARTIFACT` to the
downloaded filename (`lazyown-${VERSION}.tar.gz` or `sbom.cdx.json`) and
keeping the same identity and issuer. A matching signature binds the artifact
to the workflow run and tag; it does not replace checking that the artifact
came from the expected signed release.

## Release ordering

Platform security is reviewed before new capability is promoted. The release
workflow runs the claim lint, documentation count sync, surface freeze and
hygiene checks before publishing artifacts; see
[`docs/release-process.md`](release-process.md). The command surface is frozen
at the baseline in [`scripts/freeze_baseline.json`](../scripts/freeze_baseline.json);
new breadth belongs in reviewed addons and measurement data, not in an
unbounded core command count.
