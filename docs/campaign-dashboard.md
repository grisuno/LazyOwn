# Campaign Dashboard

The Campaign Dashboard turns `sessions/` into a replayable, live campaign
timeline. It has two contracts:

- **Campaign spine** (`modules/campaign_store.py`): one SQLite WAL database at
  `sessions/db/campaign.db` holding normalised campaign events, per-source read
  offsets, world-diff frames and the artefact manifest rows.
- **Session cortex** (`modules/session_cortex.py`): a read-only catalogue over
  `modules/session_index.py` that hashes every artefact, records provenance and
  fuses new evidence into the existing outcome bus.

The web surface extends the existing Campaign Explorer
(`lazyc2/blueprints/campaign.py`, `templates/campaign.html`) with a
Server-Sent Events stream and timeline endpoints. It never owns loop logic and
never writes under `sessions/` from a GET handler.

## Why

The loop already writes rich ledgers (`events.jsonl`, `outcomes.jsonl`,
`lazy_changes.jsonl`, `lazy/activity_*.jsonl`, `lazy/traffic_*.jsonl`,
`lazy/guard_audit_*.jsonl`, `lazy/deviations.jsonl`), but observation was
coupled to the process that published them. Running `auto_loop` from the CLI
left the C2 dashboard blind. Event sourcing removes that coupling: the ledgers
on disk are the source of truth and the dashboard is a pure reader.

## Data flow

```
auto_loop / apt_chain / C2 writes ledgers under sessions/
        |
        v
modules/campaign_ledger.py     normalize one JSONL line -> CampaignEvent
        |
        v
modules/campaign_store.py      dedupe by id, order by (ts, seq), offsets
        |
        v
modules/campaign_stream.py     tail + fan-out (SSE replay then live)
        |
        v
lazyc2/blueprints/campaign.py  /api/campaign/{stream,events,index,diff,graph}
        |
        v
templates/campaign_timeline.html + static/js/campaign_timeline.js
```

The cortex (`modules/session_cortex.py`) runs the same normalisers over the
full artefact catalogue and publishes `OutcomeEvent` rows through
`modules/outcome_bus.py`, so the world model, findings, attack graph and intel
surfaces stay the single consumers of campaign evidence.

## Security model

- **Operator-only**: every route keeps `require_operator_session`; the stream
  and queries are GET-only.
- **Path containment**: artefact paths resolve through
  `SessionIndex.resolve_safe`; the ledger only reads sources discovered by its
  own allowlisted filename rules, never caller-supplied paths.
- **Redaction at the source**: command and text fields pass through
  `core.text.redact_command_line` before they reach the spine; raw output is
  replaced by `blob:<sha256>` references.
- **Untrusted data**: artefact content is `trust=untrusted`; cortex memory is
  fenced with `modules.loop.boundary` before it enters any prompt.
- **Crypto at rest**: `*.encrypted` sources are skipped unless an explicit
  read-only decryptor is injected; a missing credential degrades with a
  warning, never fails the indexer.
- **No SQL interpolation**: filters are validated against a column allowlist.

## Configuration

`payload.json -> orchestrator.campaign` (or `campaign:` in an
`config/orchestrator.yaml` profile), resolved by
`modules.orchestrator_config.campaign_config()`:

```json
{
  "enabled": true,
  "tail_interval_sec": 1.0,
  "max_events_per_tick": 500,
  "retention_days": 30,
  "decrypt_replay": false,
  "max_stream_clients": 8,
  "stream_deadline_sec": 1800,
  "recall_facts": 4
}
```

Defaults live in `FALLBACK_CAMPAIGN`; every value is bounded before use, so a
bad payload value can never disable the caps.

## Surfaces

| Surface | Route | Notes |
|---|---|---|
| Explorer | `/campaign` | existing host/artefact index |
| Timeline | `/campaign/timeline` | SVG swimlanes, scrub, graph, ATT&CK, story |
| Events | `/api/campaign/events` | `from`, `to`, `after`, `limit` + column filters |
| SSE | `/api/campaign/stream` | replay from `since`/`Last-Event-ID`, then live tail |
| Campaign status | `/api/campaign/status` | spine, tailer and sealed-source counters |
| Cortex manifest | `/api/campaign/index` | read through `SessionIndex.resolve_safe` |
| World diff | `/api/campaign/diff` | frames up to `ts` |
| Attack graph | `/api/campaign/graph` | reconstructed at `ts` |
| Case file | `/api/campaign/export` | `format=json|md` + filters |

Every route runs behind `require_operator_session`; all of them are GET-only.

`GET /api/campaign/events` accepts `tail=1`: it selects the newest rows and
returns them in ascending order, so a campaign larger than the page cap opens
at the present instead of the oldest round. The attack graph overlays
successful access events (`lateral`, `exploited`, `owned`) on the surface nodes
at the requested timestamp. Sealed `*.encrypted` sources are counted by
`/api/campaign/status` and shown in the UI, so a sealed campaign never looks
like an empty timeline. Prior artefacts are recall memory only: the cortex
never publishes them as outcomes, and the findings and access gates ignore
rows tagged `provenance=prior`.

## CLI

```
lazy_campaign sync [--max-sources N]   index new ledger lines into the spine
lazy_campaign query [filters]         query the spine (--host, --kind, --task,
                                     --phase, --source, --worker, --guard,
                                     --from, --to, --limit, --after)
lazy_campaign stats                  row counts, offsets and source families
lazy_campaign prune [days]           apply retention
lazy_cortex index [--max N]          hash, manifest and fuse the sessions tree
lazy_cortex fuse                     alias of index
lazy_cortex status                   manifest and spine counters
lazy_cortex query <text>             recall campaign-scoped facts
lazy_cortex watch [N]                repeat the index N times
```

The C2 timeline starts the ledger tailer on the first live stream request, so a
loop launched from the CLI is visible without restarting anything.

## Tests

- `tests/test_campaign_ledger.py`: normalisers, offsets, rotation, corruption,
  redaction, encrypted skip.
- `tests/test_campaign_store.py`: schema, idempotent inserts, allowlisted
  filters, offsets, retention, read-only queries.
- `tests/test_campaign_stream.py`: SSE replay, filters, heartbeats, tailer
  lifecycle and singleton.
- `tests/test_c2_campaign.py`: route mounting, auth redirect, SSE replay,
  diff/graph time travel, index confinement, export, offline UI assets.
- `tests/test_session_cortex.py`: manifest idempotence, bus fusion dedupe,
  prior-vs-evidence separation, symlink escape rejection, memory, watch.
- `tests/test_campaign_retrieval.py`: task+campaign recall merge, dedupe,
  planner fence, no duplicate in the worker view.
- `tests/test_campaign_export.py`: JSON envelope, Markdown escaping.
- `tests/run_mutation_campaign_ledger.py` and
  `tests/run_mutation_session_cortex.py`: mutation gates (all mutants killed).
