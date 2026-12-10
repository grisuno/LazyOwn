"""Local-only reference corpus ingestion and prior aggregation.

The corpus is operator-supplied telemetry that lives outside the
repository, under the configured heavy-asset storage root. This module
never ships corpus content: it reads text telemetry, normalises it into a
stable event schema, masks secrets, pseudonymises hosts and aggregates
relative alert rates per technique.

Everything degrades to a no-op when the corpus root is absent or
disabled, so default behaviour is unchanged.

The implementation is split by responsibility: ``config`` (root and
settings), ``events`` (schema and weak labels), ``normalization`` (secret
masking and pseudonyms), ``ingestion`` (raw readers and the event store),
``priors`` (relative rates and calibration), ``planner_priors``
(tool-class yields), ``lessons``, ``remote`` (fetch and checksums),
``export`` and ``status``. This facade keeps the historical single-module
import surface intact.
"""

from __future__ import annotations

from modules.reference_corpus.config import (
    CORPUS_SUBDIR,
    ENV_CORPUS_ROOT,
    ENV_GYM_ROOT,
    REPO_ROOT,
    corpus_ready,
    gym_install_path,
    reference_corpus_config,
    reference_root,
)
from modules.reference_corpus.events import (
    ATTACK_PRIOR as ATTACK_PRIOR,
)
from modules.reference_corpus.events import (
    EPOCH_MS_THRESHOLD as EPOCH_MS_THRESHOLD,
)
from modules.reference_corpus.events import (
    HOST_CHARS as HOST_CHARS,
)
from modules.reference_corpus.events import (
    HOST_FIELD_PATHS as HOST_FIELD_PATHS,
)
from modules.reference_corpus.events import (
    MIN_WINDOW_SPAN_SEC as MIN_WINDOW_SPAN_SEC,
)
from modules.reference_corpus.events import (
    PHASE_CHARS as PHASE_CHARS,
)
from modules.reference_corpus.events import (
    PROXIMITY_FLOOR as PROXIMITY_FLOOR,
)
from modules.reference_corpus.events import (
    RULE_CHARS as RULE_CHARS,
)
from modules.reference_corpus.events import (
    RULE_FIELD_PATHS as RULE_FIELD_PATHS,
)
from modules.reference_corpus.events import (
    SCHEMA_EVENT,
    SCHEMA_PRIORS,
    SENSOR_CLASSES,
    IngestReport,
    LabelWindow,
    ReferenceEvent,
    parse_ts,
    weak_label,
)
from modules.reference_corpus.events import (
    SENSOR_FIELD_PATHS as SENSOR_FIELD_PATHS,
)
from modules.reference_corpus.events import (
    SEVERITY_CHARS as SEVERITY_CHARS,
)
from modules.reference_corpus.events import (
    SEVERITY_FIELD_PATHS as SEVERITY_FIELD_PATHS,
)
from modules.reference_corpus.events import (
    TECHNIQUE_CHARS as TECHNIQUE_CHARS,
)
from modules.reference_corpus.events import (
    TECHNIQUE_FIELD_PATHS as TECHNIQUE_FIELD_PATHS,
)
from modules.reference_corpus.events import (
    TEXT_DEFAULT_CHARS as TEXT_DEFAULT_CHARS,
)
from modules.reference_corpus.events import (
    TS_FIELD_PATHS as TS_FIELD_PATHS,
)
from modules.reference_corpus.events import (
    first_path as first_path,
)
from modules.reference_corpus.export import DEFAULT_EXPORT_LIMIT, export_window, rule_from_field
from modules.reference_corpus.ingestion import (
    MAX_FILE_BYTES,
    MAX_LINE_CHARS,
    ingest,
    iter_raw_files,
    iter_raw_lines,
    load_sensor_map,
    load_technique_map,
    load_windows,
    normalize_row,
    read_events,
)
from modules.reference_corpus.ingestion import (
    _read_jsonl_rows as _read_jsonl_rows,
)
from modules.reference_corpus.ingestion import (
    _read_yaml as _read_yaml,
)
from modules.reference_corpus.ingestion import (
    _safe_stem as _safe_stem,
)
from modules.reference_corpus.ingestion import (
    _text as _text,
)
from modules.reference_corpus.lessons import (
    DEFAULT_LESSON_LIMIT,
    append_lessons,
    lessons_context,
    lessons_from_traffic,
    load_lessons,
    rank_lessons,
)
from modules.reference_corpus.lessons import (
    _lesson_tokens as _lesson_tokens,
)
from modules.reference_corpus.normalization import (
    GZIP_SUFFIX,
    TEXT_SUFFIXES,
    command_secrets,
    local_salt,
    mask_secrets,
    pseudonymize,
    redact_values,
    scrub_tree,
)
from modules.reference_corpus.normalization import (
    _secrets_in_value as _secrets_in_value,
)
from modules.reference_corpus.normalization import (
    salt_path as salt_path,
)
from modules.reference_corpus.planner_priors import (
    _command_failed as _command_failed,
)
from modules.reference_corpus.planner_priors import (
    _read_replay_rows as _read_replay_rows,
)
from modules.reference_corpus.planner_priors import (
    planner_priors_from_replay,
    planner_priors_from_verb_priors,
    write_planner_priors,
)
from modules.reference_corpus.priors import (
    DEFAULT_CALIBRATION_WEIGHT,
    aggregate_priors,
    calibration_from_priors,
    coverage_gap,
    load_priors,
    write_priors,
)
from modules.reference_corpus.priors import (
    _beta_mean as _beta_mean,
)
from modules.reference_corpus.priors import (
    _matching_prior as _matching_prior,
)
from modules.reference_corpus.priors import (
    _relative_risk as _relative_risk,
)
from modules.reference_corpus.priors import (
    _technique_matches as _technique_matches,
)
from modules.reference_corpus.priors import (
    _window_union_minutes as _window_union_minutes,
)
from modules.reference_corpus.remote import (
    _snapshot_download as _snapshot_download,
)
from modules.reference_corpus.remote import (
    fetch_remote,
    verify_checksums,
)
from modules.reference_corpus.status import status

__all__ = [
    "CORPUS_SUBDIR",
    "DEFAULT_CALIBRATION_WEIGHT",
    "DEFAULT_EXPORT_LIMIT",
    "DEFAULT_LESSON_LIMIT",
    "ENV_CORPUS_ROOT",
    "ENV_GYM_ROOT",
    "GZIP_SUFFIX",
    "IngestReport",
    "LabelWindow",
    "MAX_FILE_BYTES",
    "MAX_LINE_CHARS",
    "REPO_ROOT",
    "ReferenceEvent",
    "SCHEMA_EVENT",
    "SCHEMA_PRIORS",
    "SENSOR_CLASSES",
    "TEXT_SUFFIXES",
    "aggregate_priors",
    "append_lessons",
    "calibration_from_priors",
    "command_secrets",
    "corpus_ready",
    "coverage_gap",
    "export_window",
    "fetch_remote",
    "gym_install_path",
    "ingest",
    "iter_raw_files",
    "iter_raw_lines",
    "lessons_context",
    "lessons_from_traffic",
    "load_lessons",
    "load_priors",
    "load_sensor_map",
    "load_technique_map",
    "load_windows",
    "local_salt",
    "mask_secrets",
    "normalize_row",
    "parse_ts",
    "planner_priors_from_replay",
    "planner_priors_from_verb_priors",
    "pseudonymize",
    "rank_lessons",
    "read_events",
    "redact_values",
    "reference_corpus_config",
    "reference_root",
    "rule_from_field",
    "scrub_tree",
    "status",
    "verify_checksums",
    "weak_label",
    "write_planner_priors",
    "write_priors",
]
