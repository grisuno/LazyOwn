# modules/apt_distil

Scenario-conditioned campaign experience distillation for `auto_loop`, gyms and EDR labs.

| File | Responsibility |
|------|----------------|
| `fingerprint.py` | Stable scenario key from gym/challenge, scenario, EDR profile and service stack (target IPs excluded). |
| `store.py` | SQLite experience ledger (`sessions/apt_distil/experience.db`) with idempotent attempts, action statistics and detection counts. |
| `ranker.py` | Beta-smoothed success posterior with detection and cost penalties. |
| `prompt.py` | Bounded planner/worker prior blocks and summary projections. |
| `distill.py` | Terminal-task ingestion from traffic/intents plus EDR observation and event-log parsing. |
| `sources.py` | Adapters for CTF captures and WinBox event logs into the ledger. |
| `epochs.py` | Repeated gym epoch runner, auto epoch append on terminal gym tasks (`record_auto_epoch`), learning-curve summary, JSON report persistence and chain/loop gym execution. |

The terminal `task_outcome.persist` hook calls `distill.record_task` and `epochs.record_auto_epoch`, so every finished task feeds the next campaign in the same scenario and appends one idempotent epoch row to its active gym ledger (`sessions/apt_distil/epochs/<gym>/auto_epochs.json`). `task_brief` injects the bounded prior block into planner/worker prompts. CLI: `apt_distil ingest|stats|block|scan|edr|epochs|clear`; gym runner: `gym epochs <challenge_id> --n N`.
