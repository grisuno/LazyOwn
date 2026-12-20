# Beacon mutation seed recipes

Drop `*.yaml` files here using `schema: lazyown.beacon-mutation/v1`. The
mutation engine copies the beacon source into `sessions/beacon_mutations/work/`
and applies the recipe there. A recipe may override allowlisted parameters,
build environment (`AA_*`) and unified-diff patches with a pinned SHA-256.

Promoted winners live in `sessions/beacon_mutations/profiles/`; copy one here
to keep it as a versioned seed.

The mutation engine, acceptance gates, handoff fallback and Blister
post-exploitation sequence are documented in
[`docs/beacon-mutation.md`](../../docs/beacon-mutation.md).
