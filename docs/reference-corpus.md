# Reference corpus

The reference corpus is operator-supplied telemetry from a prior engagement
that lives outside this repository. LazyOwn uses it offline to calibrate
detection estimates, seed planner priors, distill chains and benchmark the
autonomous loop against a recorded policy. Nothing from the corpus is
committed, bundled or redistributed.

## Boundaries

- The corpus root resolves from `LAZYOWN_REFERENCE_CORPUS`, then
  `orchestrator.reference_corpus.root`, then `GYM_INSTALL_PATH/reference-corpus`.
  The configured gym storage path is read as-is and never rewritten.
- Durable artefacts stay on that root. `sessions/reference-corpus/` holds only
  rebuildable cache and scratch, which `clean --force` removes.
- Corpus content is evidence, never scope. Do not bind a loop target to any
  address taken from it, and do not execute tools shipped inside it.
- Derived events keep a `raw_ref` pointer instead of raw payloads, mask
  credential-shaped values and pseudonymise host names by default.
- External overlays (addons, playbooks, verb manifests, chains, fallback and
  prior overlays) are read from the heavy-asset root. `orchestrator.overlays.checksums`
  optionally pins their SHA-256: a configured file that does not match is skipped
  with a warning, never loaded.

## Layout

```text
<root>/
  raw/                  immutable download
  mappings/
    sensors.yaml        source label -> generic sensor class
    techniques.yaml     rule/alert name -> technique id
    verbs.yaml          recorded tool -> LazyOwn verb
  labels/
    windows.yaml        weak-label time windows
    reference_metrics.json
    denylist.txt        local strings that must never reach the repo
    salt.txt            pseudonymisation salt (0600)
  derived/
    events/             normalised NDJSON
    priors/             detection, tool-class and crown-jewel priors
    chains/             distilled chain YAML (disabled)
    lessons.jsonl
    metrics/
    bench/
```

## Commands

```text
refcorpus status
refcorpus ingest
refcorpus priors
refcorpus metrics --task T [--out PATH] [--local-cache]
refcorpus chains --transcript FILE --map FILE
refcorpus bench --replay FILE
refcorpus purple --rule FILE --target FILE --control FILE
refcorpus rules --field F --eq V
refcorpus graph --flows FILE
refcorpus azure-assets
refcorpus label --job NAME [--limit N]
refcorpus pipeline [--jobs a,b]
```

`metrics` works on any existing loop task: it reads the audit trail, the
exploration graph and the token ledger, and writes one
`reference-metrics/v1` document that can be compared with a baseline.

`azure-assets` reads the cloud infrastructure snapshots that ship next to the
logs (`vms.json`, `keyvaults.json`, `role-assignments.json`, `nsgs.json`) and
writes a normalised `derived/assets/azure.json` plus a role-scored
`derived/priors/role_priors.json`. Hosts are classified by role
(domain controller, certificate authority, key vault, Kubernetes, file/web
server, workstation), which the alert-only telemetry cannot tell you. The
inventory is local-only and never feeds engagement scope.

## Event schema

```json
{"schema": "reference-event/v1", "ts": 0.0, "host_id": "abcdef012345",
 "sensor_class": "endpoint", "technique": "T1003.006", "source_rule": "...",
 "severity": "high", "phase": "credential_access", "confidence": 0.5,
 "raw_ref": "file.jsonl:42"}
```

## Campaign distillation and overlays

`refcorpus distill --task T` turns one loop trace into an overlay tree under
`<root>/derived/campaigns/T/`:

- `chains/` — validated `apt_chain` YAML;
- `playbooks/` — an APT playbook grouped by kill-chain phase;
- `lazyaddons/` — a trigger-only wrapper for the distilled chain;
- `verb_manifests/` — conservative manifests for observed verbs that lack one.

The framework discovers those directories automatically (addons, playbooks,
verb manifests and chains), always after the shipped catalogue, so a local
overlay can add names but never shadow a repository file. Everything remains
read-only except the repository catalogue itself.

`refcorpus planner-priors --verb-priors <file>` derives tool-class priors from
the loop's own outcome ledger, and `refcorpus seed` initialises only absent Q
cells from the local prior file. `refcorpus calibrate` blends corpus relative
rates into the detection oracle when detection priors exist.

## Method honesty

With logs only, the corpus supports relative alert rates and coverage gaps,
not an absolute detection probability. Absolute posteriors require per-step
labels; until those exist, calibration weight is capped and documented as
weak evidence.

Calibration is also one-way at the oracle: a corpus rate may raise a rule's
detection estimate but never lower it. A low rate is absence of evidence under
weak labels, not proof that an action became stealthier.
