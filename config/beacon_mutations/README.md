# Beacon mutation seed recipes

Drop `*.yaml` files here using `schema: lazyown.beacon-mutation/v1`.
`target: beacon` (default) builds the Windows beacon; `target:
blacksandbeacon` (aliases `bsb`, `blackwraith`) builds the Linux BlackSandBeacon
v4 compile-on-victim variant. The mutation engine copies the target source
into `sessions/beacon_mutations/work/` and applies the recipe there. A recipe
may override allowlisted parameters, build environment (`AA_*`) and
unified-diff patches with a pinned SHA-256.

Linux seed recipes: `blacksandbeacon_bw_baseline.yaml` and
`blacksandbeacon_bw_low_noise.yaml` (compile-on-victim, sealed slots, Linux
C2-aligned config). Windows seed recipes remain `windows_lab_baseline.yaml`
and `windows_low_noise.yaml`.

Promoted winners live in `sessions/beacon_mutations/profiles/`; copy one here
to keep it as a versioned seed.

The mutation engine, acceptance gates, handoff fallback and Blister
post-exploitation sequence are documented in
[`docs/beacon-mutation.md`](../../docs/beacon-mutation.md).
