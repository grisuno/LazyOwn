# Session Cortex specification

Normative contract for the campaign spine, the ledger normalisers and the
cortex manifest. Implementations: `modules/campaign_ledger.py`,
`modules/campaign_store.py`, `modules/session_cortex.py`,
`modules/campaign_stream.py`.

## CampaignEvent

One normalised row. `id` is the durable idempotency key.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | string | yes | `sha1(source|line_offset|line_sha1)`, 40 hex chars |
| `seq` | int | store-assigned | monotonic, never reused |
| `ts` | float | yes | epoch seconds; ISO input is parsed, invalid becomes `0.0` |
| `task_id` | string | no | `t\d+` when the source carries it |
| `intent_id` | string | no | stringified node id |
| `worker` | string | no | worker or engine name |
| `host` | string | no | IP or hostname, never a task slug |
| `kind` | string | yes | source-specific kind (`exploit`, `bash`, `guard`, ...) |
| `phase` | string | no | kill-chain phase hint |
| `mitre_id` | string | no | technique id |
| `cve` | string | no | CVE id |
| `severity` | string | no | `critical|high|medium|low|info` |
| `confidence` | float | no | `0.0..1.0` |
| `success` | bool | no | only when the source states it |
| `guard` | string | no | `allow|ask|deny` |
| `detection_prob` | float | no | `0.0..1.0` |
| `title` | string | no | short human label, redacted |
| `text` | string | no | bounded detail, redacted |
| `command` | string | no | redacted command line |
| `output_ref` | string | no | `blob:<sha256>` of the raw output |
| `artifacts` | list[string] | no | related sessions-relative paths |
| `source` | string | yes | sessions-relative source file |
| `line_offset` | int | yes | zero-based line index in the source |
| `provenance` | string | yes | `campaign|prior|operator` |
| `trust` | string | yes | `untrusted` unless the operator shell produced it |

Invariants:

1. Normalisers never raise: a malformed line yields `None` and increments the
   error counter.
2. No field ever carries an unredacted secret. `command` and `text` pass
   through `core.text.redact_command_line`; `output` becomes `output_ref`.
3. `host` is a network identifier. Task slugs never enter the host field.
4. Replaying the same source twice produces zero new rows (unique `id`).
5. A truncated or rotated file resets its offset to zero and re-indexes; the
   unique `id` keeps the replay idempotent.

## Source families (ledger)

| Pattern (sessions-relative) | Kind family |
|---|---|
| `outcomes.jsonl` | outcome bus audit |
| `events.jsonl` | unified event bus |
| `lazy_changes.jsonl` | world diff |
| `lazy/activity_<task>.jsonl` | loop activity |
| `lazy/traffic_<task>.jsonl` | loop traffic |
| `lazy/guard_audit_<task>.jsonl` | guard decisions |
| `lazy/deviations.jsonl` | planned-vs-actual |
| `decisions.jsonl` | planner decisions |
| `autonomous_events.jsonl` | daemon stream |
| `worker_traces.jsonl` | worker traces |
| `beacon_*.records.jsonl` | beacon telemetry |
| `metrics.jsonl` | CLI command metrics |

A source ending in `.encrypted` matches its base pattern and is skipped
unless a decryptor is injected (`decrypt_replay`).

## Spine schema (SQLite, WAL)

```sql
campaign_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT UNIQUE NOT NULL, ts REAL NOT NULL, ... , trust TEXT NOT NULL)
file_offsets(source TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER,
  last_line INTEGER, updated_at REAL)
world_frames(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, ip TEXT,
  kind TEXT, port INTEGER, before TEXT, after TEXT, detected REAL)
artifacts(path TEXT PRIMARY KEY, kind TEXT, task_id TEXT, host TEXT,
  ts REAL, size INTEGER, sha256 TEXT, provenance TEXT, trust TEXT,
  fused INTEGER)
```

`PRAGMA user_version` carries the schema version. Readers open
`file:<path>?mode=ro`; the indexer owns the single writer connection per
process. Filters are allowlisted columns; values are always bound parameters.

## Manifest

`sessions/campaign_index.json`, written atomically:

```json
{
  "version": 1,
  "generated_at": 1796700000.0,
  "sessions_root": "sessions",
  "artifacts": [
    {"path": "sessions/attribution_t0071.json", "kind": "other",
     "task_id": "t0071", "host": "192.168.56.10", "ts": 1796700000.0,
     "size": 4213, "mtime_ns": 1796700000000000000, "sha256": "...",
     "provenance": "campaign",
     "trust": "untrusted", "fused": true, "event_ids": ["..."]}
  ]
}
```

## SSE envelope

```
event: event|world_diff|heartbeat|snapshot
id: <seq>
data: {"seq": 12, "ts": 1796700698.8, "data": {...CampaignEvent...}}
```

`GET /api/campaign/stream?since=<seq>` first replays every row with
`seq > since`, then tails new rows. `live=0` closes after replay.
Heartbeats keep proxies from buffering. Every subscriber has a bounded queue;
a slow consumer drops the oldest frame instead of growing memory.

## Cortex fusion

1. Index every `SessionIndex` artefact; hash the content.
2. Skip unchanged artefacts (`sha256` equal to the manifest row).
3. Normalise ledger families through `campaign_ledger`; non-ledger families
   produce summary `OutcomeEvent`s (attribution, scans, bloodhound archives).
4. Insert rows into the spine (durable dedupe) before publishing to the bus.
5. Mark `fused=true` only after the row exists in the spine. Bus delivery is
   best-effort and never changes the fused flag. `fused` means "no pending
   fusion work": ledger artefacts are already ingested by the ledger sync and
   non-fusable kinds carry `event_ids: []`.
5.1. `provenance=prior` artefacts are never published to the outcome bus.
   They become campaign memory from the artefact table instead, so recall
   sees history while no finding, credential or access gate can treat it as
   current evidence. `row_from_event` also drops any event tagged prior, and
   the foothold/lateral gates skip prior-tagged ledger rows.
6. `provenance=prior` for historical artefacts indexed before the runtime
   start; the loop stop gates keep filtering by `recorded_at`, so prior memory
   is context, never evidence.

## Tail, graph and sealed sources

- `GET /api/campaign/events?tail=1` selects the newest rows and returns them
  ascending, so a long campaign opens at the present.
- `GET /api/campaign/graph?ts=` overlays successful access events on the
  surface nodes: `lateral` < `exploit` < `shell` map to `lateral`,
  `exploited` and `owned`.
- `GET /api/campaign/status` reports spine counters, tailer health and the
  number of sealed `*.encrypted` sources; the UI displays the sealed count.

## Acceptance

- Two consecutive indexes produce identical manifests and zero new rows.
- A campaign launched from the CLI appears in the web stream without the
  process that wrote it.
- Scrub to any `ts` reconstructs the world-diff and graph state at that
  instant.
- No test can make the cortex execute content from an artefact.
