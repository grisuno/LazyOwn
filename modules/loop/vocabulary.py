"""Shared loop vocabulary constants.

Leaf module: it imports nothing from the loop package, so both
``modules.lazy_loop`` and the ``modules.loop`` helpers can read the same
tuples without creating an import cycle. ``modules.lazy_loop`` re-exports
these names for backwards compatibility.
"""

from __future__ import annotations

TASK_STATUSES = ("queued", "running", "paused", "done", "failed", "timeout", "exhausted", "handoff")
TERMINAL_TASK_STATES = ("done", "failed", "timeout", "exhausted", "handoff")
CONSTRAINT_TYPES = ("allow", "deny")
CONSTRAINT_SCOPES = ("planner", "worker", "both")
SEV_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4, "": 5}
EXPLORATION_NODE_KINDS = ("goal", "intent", "fact", "finding", "hint", "constraint", "hypothesis")
EXPLORATION_TERMINAL_STATES = ("done", "blocked", "exhausted", "stopped", "deleted")
EXPLORATION_ACTIVE_STATES = ("pending", "open", "running")
INTENT_OPEN_STATES = ("pending", "open")
EDGE_KINDS = ("spawns", "derived_from", "yields", "proves", "anchors")
DEFAULT_PRIORITY = 5
MAX_PRIORITY = 10
EVIDENCE_ROLES = ("baseline", "proof", "verification", "supporting", "request", "response")
LLM_EMPTY_RETRIES = 2
RAW_LOG_TASK_LIMIT = 50
DEFAULT_COLD_THRESHOLD = 50
DEFAULT_COLD_DEBOUNCE_SEC = 300.0
ENGINE_DEFAULT_MAX_ROUNDS = 10
ENGINE_DEFAULT_WORKERS = 3
ENGINE_DEFAULT_WORKER_ROUND_TIMEOUT_SEC = 900.0
TRAFFIC_KINDS = ("bash", "http", "note")
WIRE_CAPTURE_DEFAULT = True
TRAFFIC_INLINE_CUTOFF = 256 * 1024
TRAFFIC_PREVIEW = 8192

__all__ = [
    "CONSTRAINT_SCOPES",
    "DEFAULT_COLD_DEBOUNCE_SEC",
    "DEFAULT_COLD_THRESHOLD",
    "DEFAULT_PRIORITY",
    "ENGINE_DEFAULT_MAX_ROUNDS",
    "ENGINE_DEFAULT_WORKERS",
    "ENGINE_DEFAULT_WORKER_ROUND_TIMEOUT_SEC",
    "EDGE_KINDS",
    "EVIDENCE_ROLES",
    "EXPLORATION_ACTIVE_STATES",
    "EXPLORATION_NODE_KINDS",
    "EXPLORATION_TERMINAL_STATES",
    "INTENT_OPEN_STATES",
    "MAX_PRIORITY",
    "RAW_LOG_TASK_LIMIT",
    "CONSTRAINT_TYPES",
    "SEV_RANK",
    "LLM_EMPTY_RETRIES",
    "TASK_STATUSES",
    "TERMINAL_TASK_STATES",
    "TRAFFIC_INLINE_CUTOFF",
    "TRAFFIC_KINDS",
    "TRAFFIC_PREVIEW",
    "WIRE_CAPTURE_DEFAULT",
]
