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
| Unpatched dependency advisories (accepted risk, compensating guard) | `tests/test_dependency_advisory_guards.py` (`test_no_imagemath_usage_in_production`, `test_no_bleach_linkify_or_email_parsing_in_production`, `test_sanitize_html_bounds_input_before_bleach`) | Eight moderate advisories remain open in third-party packages; reachable only through `PIL.ImageMath` and `bleach` `linkify`/`Linker`/`parse_email` paths LazyOwn does not use, guarded by AST tests and bounded input before bleach |
| MCP permission gate and audit | `skills/lazyown_permissions.py`, `skills/lazyown_mcp.py`, `tests/test_permissions_audit_chain.py` | Per-tool allow/deny/ask rules with SHA-256 hash-chained audit log |
| MCP group authorization | `skills/lazyown_permissions.py`, `skills/mcp_tools/manage_permissions.py`, `tests/test_permissions_audit_chain.py` | Opt-in `recon-read|C2|exploit|admin` surface partitioning |
| Loop/beacon audit hash chain | `modules/loop_audit.py`, `tests/test_loop_audit_chain.py` | Tamper-evident operator/beacon timeline linkage |
| Signed scope policy | `core/signed_scope.py`, `core/command_scope.py`, `tests/test_oidc_and_signed_scope.py` | Ed25519-signed scope document with mandatory public-key pin, monotonic version high-water anti-replay and fail-closed rejection on tamper/unpin/replay |
| Estorides scope expansion approval and audit | `modules/estorides_importer.py`, `cli/commands/estorides.py`, `tests/test_estorides_plate.py` | Scope never expands by default; expansion requires a verified operator approval record with principal+reason, shows exact filtered additions before confirmation, disables `--yes` headless/autonomous, validates declared IP/domain shape without CIDR prefixes, rejects payload-stored signing keys, writes intent+result audit events with literal additions, and re-signs pinned scope with a monotonic version |
| Untrusted-data boundary toggle | `modules/loop/boundary.py`, `modules/orchestrator_config.py`, `lazyc2/blueprints/loop_compat.py`, `tests/test_security_review_hardening.py` | Default-on fence fails closed on configuration errors, but `boundary.enabled` is a `manage_policy` runtime toggle via `/api/loop/config`: untrusted-data fencing is configurable policy, not an invariant |
| OIDC RS256 and mTLS pin helpers | `core/oidc_auth.py`, `tests/test_oidc_and_signed_scope.py` | Offline RS256/JWKS verification and certificate pinning helpers |
| External toolchain pin/SBOM | `modules/toolchain_pins.py`, `scripts/toolchain_pins.py`, `external/toolchain.lock.json`, `tests/test_toolchain_pins.py` | Locked compilers/flags/external repo HEADs, CycloneDX SBOM, rebuild compare |
| Native SOCKS5 adapter | `modules/socks_proxy_native.py`, `tests/test_socks_proxy_native.py` | RFC 1928/1929 password auth, ACLs and injected relay connector |
| Passive JA3 measurement | `modules/ja3_measure.py`, `tests/test_ja3_measure.py` | Real ClientHello JA3 plus configured-vs-measured delta |
| Go uTLS profile binding | `sessions/implant/implant_crypt.go`, `modules/c2_builder.py`, `tests/test_tls_profile_binding.py` | Build-time profile selection replaces random hello choice |
| Versioned negative controls | `config/negative_controls.json`, `modules/loop/negative_controls.py`, `tests/test_negative_controls.py` | Reusable retest controls with legacy override |
| Linux sleep-mask emitter | `modules/linux_sleep_emitter.py`, `detection_kit/yara/lazyown_linux_sleep_mask.yar`, `tests/test_linux_sleep_emitter.py` | Native emitter plus compile/run test and YARA detection |
| Epoch key ratchet and signed tasking ledger | `modules/key_ratchet.py`, `modules/beacon_protocol.py`, `sessions/implant/beacon_protocol.go`, external `lb2` libraries, `tests/test_protocol_ratchet_parity.py` | Forward-secure rekey primitive, Ed25519-signed ledger and Python/Go/C wire parity |
| Beacon/2 C protocol parity | `external/.exploit/beacon/lb2/*`, `external/.exploit/blacksandbeacon/include/lb2/*`, `tests/test_protocol_ratchet_parity.py` | Shared ratchet wire vector, strict base64, session-id validation, bounded HTTP responses, fail-closed curl pins |
| Beacon generator decomposition | `external/.exploit/beacon/gen_beacon.sh`, `templates/*.in`, `render_template.py` | Generated C sources live in templates; generator owns config/build/staging only |
| Formal vulnerability disclosure policy | `SECURITY.md` | Private report, safe harbor, coordinated disclosure |
| Detection kit for blue teams | `detection_kit/README.md`, `tests/test_detection_kit.py` | Public defensive artifact |

## Gaps and next release gates

These are priorities, not shipped claims:

1. **Reproducible builds including the external toolchain (partial).**
   Python dependencies are pinned in `requirements.txt` and `uv.lock`, and the
   SBOM records the installed set. The external toolchain now has a pinned
   lock (`external/toolchain.lock.json`), external CycloneDX SBOM and a rebuild
   comparison helper; CI comparative rebuilds and hermetic downloads remain
   open.
2. **Third-party security audit.** Not yet commissioned. Do not describe the
   framework as independently audited until a report is linked here.
3. **C2 OIDC/mTLS integration (helpers shipped, wiring open).** Group-level MCP
   authorization now ships opt-in (`recon-read`, `c2`, `exploit`, `admin`),
   and offline OIDC RS256/JWKS verification plus mTLS certificate pinning
   helpers exist with tests. The Flask/C2 auth middleware still uses the
   existing boot/RBAC path until these helpers are wired there.
4. **Unpatched dependency advisories (accepted risk, path unreachable).** Eight
   moderate advisories remain open in the dependency tree. The
   vulnerable APIs (`PIL.ImageMath` division/modulo and Bleach
   `linkify`/`Linker`/`parse_email`) are not used by LazyOwn;
   `tests/test_dependency_advisory_guards.py` is the compensating guard and
   fails closed (`test_no_imagemath_usage_in_production`,
   `test_no_bleach_linkify_or_email_parsing_in_production`) if those paths are
   reintroduced, while `test_sanitize_html_bounds_input_before_bleach` bounds
   input before bleach. Patch when upstream releases are available.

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
