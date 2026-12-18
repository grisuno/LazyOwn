"""Scenario-conditioned campaign experience distillation.

``apt_distil`` closes the loop between finished campaigns and future planning:
it fingerprints the scenario (gym, EDR profile, service stack), records
positive/negative/detection outcomes in a SQLite ledger, ranks actions with
Beta posteriors and exposes bounded prompt blocks plus repeat-epoch reports.
"""

from modules.apt_distil.distill import (
    ingest_task,
    record_edr_observation,
    record_edr_text,
    record_task,
)
from modules.apt_distil.epochs import (
    EpochRecord,
    metrics_from_task,
    render_summary,
    run_epochs,
    run_gym_epochs,
    summarize,
)
from modules.apt_distil.fingerprint import normalize_action_id, scenario_fingerprint
from modules.apt_distil.prompt import planner_block, rank_for_task, render_block, summary, worker_block
from modules.apt_distil.ranker import beta_mean, rank_actions, score_stats
from modules.apt_distil.store import (
    action_stats,
    clear,
    default_db_path,
    list_attempts,
    record_attempt,
    record_attempts,
    scenario_summary,
    task_attempt_count,
    task_detections,
)

__all__ = [
    "EpochRecord",
    "action_stats",
    "beta_mean",
    "clear",
    "default_db_path",
    "ingest_task",
    "list_attempts",
    "metrics_from_task",
    "normalize_action_id",
    "planner_block",
    "rank_actions",
    "rank_for_task",
    "record_attempt",
    "record_attempts",
    "record_edr_observation",
    "record_edr_text",
    "record_task",
    "render_block",
    "render_summary",
    "run_epochs",
    "run_gym_epochs",
    "scenario_fingerprint",
    "scenario_summary",
    "score_stats",
    "summarize",
    "summary",
    "task_attempt_count",
    "task_detections",
    "worker_block",
]
