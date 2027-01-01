"""Consolidate campaign evidence for LLM prompts and campaign ML analysis.

One campaign spreads across manifests, feedback artifacts, task graphs,
audit logs and EDR correlation rows. This module reads those artifacts
without mutating them and emits:

- a bounded consolidated view (tasks, findings, commands, repeated errors,
  blocked patterns, EDR/TTD, artifacts and an ``avoid`` list);
- a compact fenced-block renderer for planner/worker prompts so agents stop
  repeating commands and errors already seen in the campaign;
- a pure-stdlib ML report over similar campaigns and task epochs (linear
  trends, regression flags, next-point projections, threat and defense
  models).

All reads are fail-soft; the consolidator never raises on missing files.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

CAMPAIGN_DIR = Path("sessions") / "campaigns"
FEEDBACK_SUFFIX = "_feedback.json"
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
BOX_RE = re.compile(r"[╭╮╰╯│─═┌┐└┘├┤┬┴┼]")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
SPACE_RE = re.compile(r"\s+")

MAX_COMMAND_CHARS = 300
MAX_ERROR_CHARS = 180
MAX_FINDING_CHARS = 180
MAX_ARTIFACTS = 60
DEFAULT_LIMITS = {"tasks": 40, "commands": 30, "errors": 12, "findings": 30}

_SUCCESS_STATUSES = {"done", "success", "achieved", "completed"}
_TTD_METRICS = ("ttd_sec",)

_LOG = logging.getLogger(__name__)
_PROMPT_CONTEXT_DROPS: Counter = Counter()
_PROMPT_CONTEXT_DROP_LOCK = threading.Lock()


def prompt_context_drops() -> dict[str, int]:
    """Return counts of prompt contexts dropped by fail-closed reason."""
    with _PROMPT_CONTEXT_DROP_LOCK:
        return dict(_PROMPT_CONTEXT_DROPS)


def _drop_prompt_context(reason: str, limit: int, **extra: Any) -> str:
    """Count and log one dropped campaign prompt context."""
    with _PROMPT_CONTEXT_DROP_LOCK:
        _PROMPT_CONTEXT_DROPS[reason] += 1
    _LOG.warning(
        "campaign prompt context dropped: reason=%s max_chars=%s %s",
        reason,
        limit,
        " ".join(f"{key}={value}" for key, value in sorted(extra.items())),
    )
    return ""


METRIC_DIRECTIONS = {
    "success": "higher_better",
    "success_rate": "higher_better",
    "findings": "higher_better",
    "commands_failed": "lower_better",
    "blocked": "lower_better",
    "detections": "lower_better",
    "ttd_sec": "lower_better",
    "tokens": "lower_better",
    "duration_sec": "lower_better",
}


def _campaigns_dir() -> Path:
    """Return the campaign artifact directory."""
    return Path(CAMPAIGN_DIR)


def _read_json(path: Path, default: Any) -> Any:
    """Read one JSON document under the campaigns directory or return default."""
    try:
        allowed = os.path.realpath(str(_campaigns_dir()))
        candidate = os.path.realpath(str(path))
        if not candidate.startswith(allowed + os.sep):
            return default
        return json.loads(Path(candidate).read_text(encoding="utf-8"))
    except Exception:
        return default


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read JSONL rows fail-soft, skipping malformed lines."""
    rows: list[dict[str, Any]] = []
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except Exception:
        return []
    return rows


def _safe_id(value: Any) -> str:
    """Validate a campaign/task filename identifier.

    Raises:
        ValueError: When the identifier contains path characters.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if not SAFE_ID_RE.match(text) or ".." in text:
        raise ValueError(f"invalid identifier: {text!r}")
    return text


def _clean_text(value: Any, limit: int = 200) -> str:
    """Collapse one untrusted text value into a bounded line."""
    from core.text import sanitize_untrusted_text

    text = BOX_RE.sub(" ", str(value or ""))
    return sanitize_untrusted_text(text, max(1, int(limit)))


def _chat(value: Any) -> str:
    """Return the lowercased first token of one command line."""
    return _clean_text(value, 120).split(" ", 1)[0].lower()


def _normalize_signature(value: Any, limit: int = MAX_ERROR_CHARS) -> str:
    """Normalize an error message for grouping repeats."""
    text = _clean_text(value, 400).lower()
    text = IP_RE.sub("<host>", text)
    text = NUM_RE.sub("<n>", text)
    return text[:limit]


def _confined_path(base: Path, name: str) -> Path:
    """Resolve one filename strictly inside base after realpath checks.

    Args:
        base: Allowed root directory.
        name: Relative filename to join under base.

    Returns:
        Canonical absolute path inside base.

    Raises:
        ValueError: When the resolved path escapes base.
    """
    allowed = os.path.realpath(str(base))
    candidate = os.path.realpath(os.path.join(allowed, str(name)))
    if not candidate.startswith(allowed + os.sep):
        raise ValueError(f"path escapes campaign directory: {name!r}")
    return Path(candidate)


def _contained_path(base: Path, path: str | Path) -> Path | None:
    """Return path when its realpath is confined under base, else None."""
    allowed = os.path.realpath(str(base))
    candidate = os.path.realpath(str(path))
    if not candidate.startswith(allowed + os.sep):
        return None
    return Path(candidate)


def _contained_exists(base: Path, path: str | Path) -> bool:
    """Return True when path resolves inside base and exists."""
    allowed = os.path.realpath(str(base))
    candidate = os.path.realpath(str(path))
    if not candidate.startswith(allowed + os.sep):
        return False
    return Path(candidate).exists()


def _manifest_path(campaign_id: str) -> Path:
    """Return the manifest path for a validated campaign id."""
    return _confined_path(_campaigns_dir(), f"{_safe_id(campaign_id)}.json")


def list_campaigns(*, limit: int = 50) -> list[dict[str, Any]]:
    """List campaign manifests newest first without mutating state.

    Args:
        limit: Maximum number of campaign summaries returned (clamped to 200).

    Returns:
        Campaign summary mappings with id, goal, target, task count and timestamps.
    """
    base = _campaigns_dir()
    if not base.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(base.glob("*.json")):
        if path.is_symlink() or not path.is_file() or path.stem.endswith("_feedback"):
            continue
        if not SAFE_ID_RE.match(path.stem) or ".." in path.stem:
            continue
        data = _read_json(path, {})
        if not isinstance(data, Mapping) or not data:
            continue
        raw_id = str(data.get("campaign_id") or path.stem)
        try:
            campaign_id = _safe_id(raw_id)
        except ValueError:
            continue
        if not campaign_id or campaign_id.endswith("_feedback"):
            continue
        entries = data.get("entries")
        entry_count = len(entries) if isinstance(entries, list) else 0
        mtime = path.stat().st_mtime
        rows.append(
            {
                "campaign_id": campaign_id,
                "created": float(data.get("created", mtime) or mtime),
                "updated": mtime,
                "goal": _clean_text(data.get("goal", ""), 160),
                "target": _clean_text(data.get("target", ""), 120),
                "tasks": entry_count,
            }
        )
    rows.sort(key=lambda row: (row["created"], row["updated"]), reverse=True)
    rows = [{key: row[key] for key in ("campaign_id", "created", "updated", "goal", "target", "tasks")} for row in rows]
    return rows[: max(1, min(int(limit or 50), 200))]


def _feedback_path(name: str) -> Path:
    """Return the feedback artifact path for a validated campaign or task id."""
    return _confined_path(_campaigns_dir(), f"{_safe_id(name)}{FEEDBACK_SUFFIX}")


def _load_manifest(campaign_id: str) -> dict[str, Any]:
    """Return one campaign manifest mapping or an empty dict."""
    cid = _safe_id(campaign_id)
    if not cid:
        return {}
    data = _read_json(_manifest_path(cid), None)
    if isinstance(data, dict) and isinstance(data.get("entries"), list):
        return data
    return {}


def _list_manifests(limit: int = 50) -> list[tuple[dict[str, Any], Path]]:
    """Return campaign manifests newest first."""
    rows: list[tuple[dict[str, Any], Path]] = []
    try:
        paths = sorted(_campaigns_dir().glob("*.json"))
    except Exception:
        return []
    for path in paths:
        if path.name.endswith(FEEDBACK_SUFFIX):
            continue
        data = _read_json(path, None)
        if isinstance(data, dict) and isinstance(data.get("entries"), list) and data.get("campaign_id"):
            rows.append((data, path))
    rows.sort(key=lambda item: float(item[0].get("created", 0.0) or 0.0), reverse=True)
    return rows[: max(1, int(limit or 50))]


def _tasks_records() -> dict[str, dict[str, Any]]:
    """Return task records keyed by task id."""
    try:
        from modules.lazy_loop import TaskStore

        return {str(row.get("task_id", "")): row for row in TaskStore().list() if str(row.get("task_id", "") or "")}
    except Exception:
        return {}


def _resolve_scope(campaign_id: str = "", task_id: str = "") -> dict[str, Any]:
    """Resolve campaign manifest, task ids and task scope for a request."""
    cid = _safe_id(campaign_id)
    tid = _safe_id(task_id)
    manifest: dict[str, Any] = {}
    manifest_path: Path | None = None
    if cid:
        manifest = _load_manifest(cid)
        if manifest:
            manifest_path = _manifest_path(cid)
    elif tid:
        for data, path in _list_manifests():
            entries = data.get("entries") or []
            if any(str(e.get("task_id", "")) == tid for e in entries if isinstance(e, Mapping)):
                manifest = data
                manifest_path = path
                cid = str(data.get("campaign_id", "") or "")
                break
    else:
        manifests = _list_manifests(1)
        if manifests:
            manifest, manifest_path = manifests[0]
            cid = str(manifest.get("campaign_id", "") or "")
        else:
            records = _tasks_records()
            if records:
                latest_id = max(
                    records,
                    key=lambda key: (
                        float(records[key].get("updated", 0.0) or 0.0),
                        float(records[key].get("created", 0.0) or 0.0),
                    ),
                )
                try:
                    tid = _safe_id(latest_id)
                except ValueError:
                    tid = ""
    entries = [e for e in (manifest.get("entries") or []) if isinstance(e, Mapping)]
    task_ids: list[str] = []
    for entry in entries:
        raw_task_id = str(entry.get("task_id", "") or "")
        if not raw_task_id:
            continue
        try:
            task_ids.append(_safe_id(raw_task_id))
        except ValueError:
            continue
    if tid:
        task_ids = [tid] if tid not in task_ids else task_ids
    if not task_ids and tid:
        task_ids = [tid]
    persona_by_task = {
        str(e.get("task_id", "") or ""): str(e.get("persona", "") or "")
        for e in entries
        if str(e.get("task_id", "") or "")
    }
    playbook_by_task = {
        str(e.get("task_id", "") or ""): str(e.get("playbook", "") or "")
        for e in entries
        if str(e.get("task_id", "") or "")
    }
    return {
        "campaign_id": cid,
        "task_id": tid,
        "manifest": manifest,
        "manifest_path": manifest_path,
        "entries": entries,
        "task_ids": task_ids,
        "persona_by_task": persona_by_task,
        "playbook_by_task": playbook_by_task,
    }


def _task_feedback(task_id: str) -> dict[str, Any]:
    """Return one task feedback artifact mapping."""
    data = _read_json(_feedback_path(task_id), {})
    return data if isinstance(data, dict) else {}


def _campaign_feedback(campaign_id: str) -> dict[str, Any]:
    """Return one campaign feedback artifact mapping."""
    if not campaign_id:
        return {}
    data = _read_json(_feedback_path(campaign_id), {})
    return data if isinstance(data, dict) else {}


def _feedback_rows(campaign_id: str) -> dict[str, dict[str, Any]]:
    """Return campaign feedback rows keyed by task id."""
    payload = _campaign_feedback(campaign_id)
    rows: dict[str, dict[str, Any]] = {}
    for row in payload.get("rows") or []:
        if isinstance(row, Mapping) and row.get("task_id"):
            rows[str(row["task_id"])] = dict(row)
    tasks = payload.get("tasks")
    if isinstance(tasks, Mapping):
        for value in tasks.values():
            if isinstance(value, Mapping) and value.get("task_id"):
                rows.setdefault(str(value["task_id"]), {})
                if isinstance(value.get("row"), Mapping):
                    rows[str(value["task_id"])].update(dict(value["row"]))
    return rows


def _audit_rows(task_id: str) -> list[dict[str, Any]]:
    """Return one task's audit rows fail-soft."""
    try:
        from modules.loop_audit import audit_path

        return _read_jsonl(audit_path(task_id))
    except Exception:
        return []


def _guard_rows(task_id: str) -> list[dict[str, Any]]:
    """Return one task's guard decision rows fail-soft."""
    try:
        from modules.loop_audit import guard_rows

        return guard_rows(task_id)
    except Exception:
        return []


def _task_graph_findings(task_id: str) -> list[dict[str, Any]]:
    """Return compact finding rows for one task graph."""
    try:
        from modules.lazy_loop import ExplorationGraph

        graph = ExplorationGraph(task_id)
        nodes = graph.list("finding")
    except Exception:
        return []
    rows: list[dict[str, Any]] = []
    for node in nodes:
        meta = dict(getattr(node, "meta", {}) or {})
        name = str(meta.get("name", "") or "").strip() or str(getattr(node, "text", "") or "").split(" :: ", 1)[0]
        summary = str(meta.get("summary", "") or "").strip() or str(getattr(node, "text", "") or "")
        vulnclass = str(meta.get("vulnclass", "") or "").strip()
        technique = str(meta.get("technique_id", "") or meta.get("technique", "") or "").strip()
        if not technique and vulnclass:
            try:
                from modules.killchain import technique_for_vulnclass

                technique = technique_for_vulnclass(vulnclass) or ""
            except Exception:
                technique = ""
        rows.append(
            {
                "task_id": task_id,
                "node_id": int(getattr(node, "node_id", 0) or 0),
                "name": _clean_text(name, 120),
                "summary": _clean_text(summary, MAX_FINDING_CHARS),
                "severity": str(meta.get("severity", "") or "unrated").strip().lower(),
                "status": str(meta.get("status", "") or getattr(node, "state", "") or "").strip().lower(),
                "vulnclass": vulnclass,
                "technique_id": technique,
                "updated": float(getattr(node, "updated", 0.0) or 0.0),
            }
        )
    return rows


def _task_outcome(task_id: str) -> dict[str, Any]:
    """Return the persisted task outcome or a lightweight token snapshot."""
    try:
        from modules.loop import task_outcome

        outcome = task_outcome.latest(task_id)
        if isinstance(outcome, dict) and outcome:
            return outcome
    except Exception:
        pass
    try:
        from modules.loop.tokens import TokenLedger

        return {"tokens": TokenLedger().usage(task_id)}
    except Exception:
        return {}


def _task_edr(
    task_id: str,
    feedback_row: Mapping[str, Any] | None,
    alerts: Sequence[Mapping[str, Any]],
    task_feedback: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve one task's EDR row from feedback or live correlation."""
    row = dict(feedback_row or {})
    correlation: dict[str, Any] = {}
    if isinstance(task_feedback, Mapping) and isinstance(task_feedback.get("correlation"), Mapping):
        correlation = dict(task_feedback["correlation"])
    elif row.get("correlation"):
        correlation = dict(row.get("correlation") or {})
    if not correlation and not row:
        try:
            from modules import edr_correlation

            correlation = edr_correlation.correlate_task(task_id, [dict(alert) for alert in alerts])
        except Exception:
            correlation = {}
    vendor = str(row.get("edr_vendor", "") or correlation.get("vendor", "") or "")
    alert_count = int(row.get("detections", correlation.get("alert_count", 0)) or 0)
    ttd = row.get("ttd_sec")
    if ttd is None:
        ttd = correlation.get("ttd_sec")
    containment = str(correlation.get("containment", "") or ("alerted" if ttd is not None else "missed"))
    return {
        "task_id": task_id,
        "vendor": vendor,
        "alert_count": alert_count,
        "ttd_sec": float(ttd) if isinstance(ttd, (int, float)) else None,
        "detection_trigger": str(correlation.get("detection_trigger", "") or ""),
        "containment": containment,
        "blocked_commands": int(
            max(
                int(row.get("defender_actions", 0) or 0),
                int(correlation.get("blocked_commands", 0) or 0),
            )
        ),
    }


def _task_artifact_paths(task_id: str, scoped: Mapping[str, Any]) -> list[Path]:
    """Return existing artifact paths for one task."""
    found: list[Path] = []
    campaigns = _campaigns_dir()
    feedback = _contained_path(campaigns, _feedback_path(task_id))
    if feedback is not None and _contained_exists(campaigns, feedback):
        found.append(feedback)
    try:
        from modules.loop import paths as loop_paths

        store = Path(loop_paths.STORE_DIR)
        for name in (
            f"exp_{task_id}.json",
            f"audit_{task_id}.jsonl",
            f"guard_audit_{task_id}.jsonl",
            f"activity_{task_id}.jsonl",
        ):
            candidate = _contained_path(store, store / name)
            if candidate is not None and _contained_exists(store, candidate):
                found.append(candidate)
    except Exception:
        pass
    manifest_path = scoped.get("manifest_path")
    if isinstance(manifest_path, Path):
        contained_manifest = _contained_path(campaigns, manifest_path)
        if contained_manifest is not None and _contained_exists(campaigns, contained_manifest):
            found.append(contained_manifest)
    return found


def _task_row(
    task_id: str,
    entry: Mapping[str, Any],
    record: Mapping[str, Any],
    feedback_row: Mapping[str, Any],
    task_feedback: Mapping[str, Any],
    outcome: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]],
    commands: Sequence[Mapping[str, Any]],
    blocked: Sequence[Mapping[str, Any]],
    edr: Mapping[str, Any],
) -> dict[str, Any]:
    """Build one consolidated task row."""
    status = str(record.get("status", "") or "").strip().lower()
    if "success" in feedback_row:
        success = bool(feedback_row.get("success"))
    else:
        success = status in _SUCCESS_STATUSES
    tokens = 0
    try:
        tokens = int((outcome.get("tokens") or {}).get("total", 0) or 0)
    except Exception:
        tokens = 0
    if not tokens:
        tokens = int(feedback_row.get("tokens", 0) or 0)
    duration = float(feedback_row.get("wall_time", 0.0) or 0.0)
    if not duration:
        create = float(record.get("created", 0.0) or 0.0)
        update = float(record.get("updated", 0.0) or 0.0)
        duration = max(0.0, round(update - create, 3)) if create and update else 0.0
    failed = sum(1 for row in commands if not row.get("ok", True))
    persona = str(entry.get("persona", "") or record.get("apt_persona", "") or task_feedback.get("persona", "") or "")
    return {
        "task_id": task_id,
        "persona": persona,
        "playbook": str(entry.get("playbook", "") or record.get("playbook", "") or ""),
        "goal": _clean_text(record.get("goal", ""), 160),
        "status": status or str(feedback_row.get("outcome", "") or ""),
        "outcome": str(feedback_row.get("outcome", "") or status or ""),
        "success": success,
        "target": str(feedback_row.get("target", "") or (record.get("scope") or [{}])[0].get("value", "") or ""),
        "duration_sec": duration,
        "tokens": tokens,
        "findings_total": len(findings),
        "commands": sum(int(item.get("count", 0) or 0) for item in commands),
        "commands_unique": len(commands),
        "commands_failed": failed,
        "blocked": sum(int(item.get("count", 0) or 0) for item in blocked),
        "edr": dict(edr),
        "feedback_artifact": _contained_exists(_campaigns_dir(), _feedback_path(task_id)),
    }


def _collect_commands(
    task_ids: Sequence[str],
    limit: int,
    cache: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect aggregated command rows and blocked rows."""
    stats: dict[str, dict[str, Any]] = {}
    blocked_groups: dict[str, dict[str, Any]] = {}
    audit_cache = cache.setdefault("audit", {}) if cache is not None else {}
    guard_cache = cache.setdefault("guard", {}) if cache is not None else {}
    for task_id in task_ids:
        audit = audit_cache.get(task_id)
        if audit is None:
            audit = _audit_rows(task_id)
            audit_cache[task_id] = audit
        for row in audit:
            kind = str(row.get("kind", "") or "")
            if kind == "command":
                command = _clean_text(row.get("command", ""), MAX_COMMAND_CHARS)
                if not command:
                    continue
                ok = bool(row.get("ok", True))
                item = stats.setdefault(
                    command,
                    {
                        "command": command,
                        "module": _chat(command),
                        "count": 0,
                        "ok": 0,
                        "failed": 0,
                        "tasks": [],
                        "last_output": "",
                        "last_ts": 0.0,
                    },
                )
                item["count"] += 1
                item["ok" if ok else "failed"] += 1
                if task_id not in item["tasks"]:
                    item["tasks"].append(task_id)
                ts = float(row.get("ts", 0.0) or 0.0)
                if ts >= item["last_ts"]:
                    item["last_ts"] = ts
                    output = _clean_text(row.get("output_tail", ""), MAX_ERROR_CHARS)
                    item["last_output"] = output if not ok else item["last_output"]
            elif kind == "blocked":
                source = _clean_text(row.get("source", "") or "gate", 40)
                reason = _clean_text(row.get("reason", "") or "blocked", 120)
                command = _clean_text(row.get("command", ""), MAX_COMMAND_CHARS)
                key = f"{source}:{_normalize_signature(reason)}"
                item = blocked_groups.setdefault(
                    key,
                    {
                        "source": source,
                        "reason": reason,
                        "commands": [],
                        "count": 0,
                        "tasks": [],
                        "last_ts": 0.0,
                    },
                )
                item["count"] += 1
                if command and command not in item["commands"]:
                    item["commands"].append(command)
                if task_id not in item["tasks"]:
                    item["tasks"].append(task_id)
                item["last_ts"] = max(item["last_ts"], float(row.get("ts", 0.0) or 0.0))
        if not any(str(row.get("kind", "")) == "blocked" for row in audit):
            guard_rows = guard_cache.get(task_id)
            if guard_rows is None:
                guard_rows = _guard_rows(task_id)
                guard_cache[task_id] = guard_rows
            for row in guard_rows:
                action = str(row.get("action", "") or "").strip().lower()
                if action not in ("ask", "deny", "block", "veto"):
                    continue
                source = _clean_text(row.get("source", "") or "guard", 40)
                reason = _clean_text(row.get("reason", "") or action, 120)
                command = _clean_text(row.get("command", ""), MAX_COMMAND_CHARS)
                key = f"{source}:{_normalize_signature(reason)}"
                item = blocked_groups.setdefault(
                    key,
                    {
                        "source": source,
                        "reason": reason,
                        "commands": [],
                        "count": 0,
                        "tasks": [],
                        "last_ts": 0.0,
                    },
                )
                item["count"] += 1
                if command and command not in item["commands"]:
                    item["commands"].append(command)
                if task_id not in item["tasks"]:
                    item["tasks"].append(task_id)
                item["last_ts"] = max(item["last_ts"], float(row.get("ts", 0.0) or 0.0))
    ordered = sorted(stats.values(), key=lambda item: (-item["count"], item["command"]))
    blocked = sorted(blocked_groups.values(), key=lambda item: (-item["count"], item["reason"]))
    return ordered[: max(1, int(limit or 30))], blocked


def _repeated_errors(
    commands: Sequence[Mapping[str, Any]],
    blocked: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Group failed commands and blocked actions into repeated errors."""
    groups: dict[str, dict[str, Any]] = {}
    for item in commands:
        failed = int(item.get("failed", 0) or 0)
        if failed <= 0:
            continue
        signature = _normalize_signature(item.get("last_output", "") or "command failed")
        key = f"failed:{item.get('module', '')}:{signature}"
        group = groups.setdefault(
            key,
            {
                "kind": "failed_command",
                "signature": signature or "command failed",
                "message": _clean_text(item.get("last_output", "") or "command failed", MAX_ERROR_CHARS),
                "count": 0,
                "commands": [],
                "tasks": [],
                "last_ts": float(item.get("last_ts", 0.0) or 0.0),
            },
        )
        group["count"] += failed
        if item.get("command") and item["command"] not in group["commands"]:
            group["commands"].append(item["command"])
        for task_id in item.get("tasks", []):
            if task_id not in group["tasks"]:
                group["tasks"].append(task_id)
        group["last_ts"] = max(group["last_ts"], float(item.get("last_ts", 0.0) or 0.0))
    for item in blocked:
        signature = _normalize_signature(item.get("reason", "") or "blocked")
        key = f"blocked:{item.get('source', '')}:{signature}"
        group = groups.setdefault(
            key,
            {
                "kind": "blocked",
                "signature": signature or "blocked",
                "message": _clean_text(item.get("reason", "") or "blocked", MAX_ERROR_CHARS),
                "source": str(item.get("source", "") or ""),
                "count": 0,
                "commands": [],
                "tasks": [],
                "last_ts": float(item.get("last_ts", 0.0) or 0.0),
            },
        )
        group["count"] += int(item.get("count", 0) or 0)
        for command in item.get("commands", []):
            if command and command not in group["commands"]:
                group["commands"].append(command)
        for task_id in item.get("tasks", []):
            if task_id not in group["tasks"]:
                group["tasks"].append(task_id)
        group["last_ts"] = max(group["last_ts"], float(item.get("last_ts", 0.0) or 0.0))
    ordered = sorted(groups.values(), key=lambda item: (-int(item["count"]), item["signature"]))
    for item in ordered:
        item["commands"] = item["commands"][:3]
        item["tasks"] = item["tasks"][:8]
    return ordered


def _build_avoid(
    errors: Sequence[Mapping[str, Any]],
    commands: Sequence[Mapping[str, Any]],
    findings: Sequence[Mapping[str, Any]],
) -> tuple[list[str], list[str]]:
    """Build the ``avoid`` and ``already_done`` guidance lists."""
    avoid: list[str] = []
    for error in errors[:12]:
        count = int(error.get("count", 0) or 0)
        command = (error.get("commands") or [""])[0]
        message = _clean_text(error.get("message", ""), 110)
        if error.get("kind") == "blocked":
            source = error.get("source", "")
            avoid.append(f"blocked {count}x by {source} ({message})" + (f": {command[:90]}" if command else ""))
        else:
            avoid.append(f"failed {count}x ({message})" + (f": {command[:90]}" if command else ""))
    for command in commands:
        ok = int(command.get("ok", 0) or 0)
        failed = int(command.get("failed", 0) or 0)
        if ok > 0 and failed == 0:
            avoid.append(f"already succeeded {ok}x (do not repeat unchanged): {str(command.get('command', ''))[:100]}")
        elif ok > 0 and failed > 0:
            avoid.append(
                f"partially failed ({failed}x) of {command.get('command', '')[:90]} "
                f"(last error: {_clean_text(command.get('last_output', ''), 80)})"
            )
    already_done = [
        str(command.get("command", ""))
        for command in commands
        if int(command.get("ok", 0) or 0) > 0 and int(command.get("failed", 0) or 0) == 0
    ]
    seen_findings: set[str] = set()
    for finding in findings[:10]:
        name = str(finding.get("name", "") or "")
        key = name.lower()
        if name and key not in seen_findings:
            seen_findings.add(key)
            avoid.append(f"already reported finding [{finding.get('severity', '')}]: {name[:100]}")
    return avoid[:24], already_done[:12]


def _severity_counts(findings: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Return severity counts sorted by count desc."""
    counts = Counter(str(row.get("severity", "") or "unrated") for row in findings)
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _summarize_edr(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize per-task EDR rows."""
    ttds = [float(row["ttd_sec"]) for row in rows if isinstance(row.get("ttd_sec"), (int, float))]
    containment: Counter = Counter(str(row.get("containment", "missed") or "missed") for row in rows)
    vendors = sorted({str(row.get("vendor", "")) for row in rows if row.get("vendor")})
    return {
        "rows": [dict(row) for row in rows],
        "tasks": len(rows),
        "detected": len(ttds),
        "alerts": sum(int(row.get("alert_count", 0) or 0) for row in rows),
        "mean_ttd_sec": round(sum(ttds) / len(ttds), 3) if ttds else None,
        "min_ttd_sec": min(ttds) if ttds else None,
        "max_ttd_sec": max(ttds) if ttds else None,
        "containment": dict(containment),
        "vendors": vendors,
    }


def consolidate(
    campaign_id: str = "",
    task_id: str = "",
    *,
    max_commands: int = 30,
    max_errors: int = 12,
    max_findings: int = 30,
    max_chars: int = 1200,
) -> dict[str, Any]:
    """Build the consolidated campaign view for prompts and operators.

    Args:
        campaign_id: Campaign identifier; empty uses the task's campaign or
            the newest manifest.
        task_id: Optional single-task scope.
        max_commands: Maximum aggregated command rows.
        max_errors: Maximum repeated-error rows.
        max_findings: Maximum finding rows.
        max_chars: Maximum prompt-context characters.

    Returns:
        JSON-ready consolidated mapping, including ``prompt_context``.

    Raises:
        ValueError: When ``campaign_id`` or ``task_id`` is not a safe id.
    """
    scoped = _resolve_scope(campaign_id, task_id)
    cid = str(scoped["campaign_id"] or "")
    manifest = dict(scoped["manifest"] or {})
    task_ids = list(scoped["task_ids"] or [])
    records = _tasks_records()
    feedback_rows = _feedback_rows(cid)
    try:
        from modules.loop.ttp_metrics import load_detection_events

        alerts = load_detection_events()
    except Exception:
        alerts = []
    tasks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    edr_rows: list[dict[str, Any]] = []
    all_commands: list[dict[str, Any]] = []
    all_blocked: list[dict[str, Any]] = []
    entries_by_task = {
        str(e.get("task_id", "")): e for e in scoped["entries"] if isinstance(e, Mapping) and e.get("task_id")
    }
    command_cache: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for tid in task_ids:
        entry = entries_by_task.get(tid, {})
        record = records.get(tid, {})
        task_feedback = _task_feedback(tid)
        feedback_row = feedback_rows.get(tid, {})
        if not feedback_row and isinstance(task_feedback.get("row"), Mapping):
            feedback_row = dict(task_feedback["row"])
        outcome = _task_outcome(tid)
        task_findings = _task_graph_findings(tid)
        commands, blocked = _collect_commands([tid], max_commands, command_cache)
        edr = _task_edr(tid, feedback_row, alerts, task_feedback)
        tasks.append(
            _task_row(
                tid,
                entry,
                record,
                feedback_row,
                task_feedback,
                outcome,
                task_findings,
                commands,
                blocked,
                edr,
            )
        )
        findings.extend(task_findings)
        edr_rows.append(edr)
    all_commands, all_blocked = _collect_commands(task_ids, max_commands, command_cache)
    all_commands = all_commands[: max(1, int(max_commands or 30))]
    all_blocked = all_blocked[: max(1, int(max_errors or 12))]
    errors = _repeated_errors(all_commands, all_blocked)[: max(1, int(max_errors or 12))]
    findings.sort(key=lambda row: (-float(row.get("updated", 0.0) or 0.0), row.get("name", "")))
    severity_counts = _severity_counts(findings)
    try:
        from modules.loop.vocabulary import SEV_RANK

        findings.sort(
            key=lambda row: (
                SEV_RANK.get(str(row.get("severity", "")), 9),
                -float(row.get("updated", 0.0) or 0.0),
            )
        )
    except Exception:
        pass
    avoid, already_done = _build_avoid(errors, all_commands, findings)
    artifacts: list[str] = []
    feedback_artifact_path: Path | None = None
    campaigns = _campaigns_dir()
    if cid:
        feedback_candidate = _contained_path(campaigns, _feedback_path(cid))
        if feedback_candidate is not None and _contained_exists(campaigns, feedback_candidate):
            feedback_artifact_path = feedback_candidate
            artifacts.append(str(feedback_candidate))
    if scoped.get("manifest_path"):
        try:
            manifest_text = str(scoped["manifest_path"])
            if manifest_text not in artifacts and _contained_exists(campaigns, manifest_text):
                artifacts.append(manifest_text)
        except Exception:
            pass
    for tid in task_ids:
        for path in _task_artifact_paths(tid, {"manifest_path": scoped.get("manifest_path")}):
            text = str(path)
            if text not in artifacts:
                artifacts.append(text)
    campaign_metrics = {
        "tasks": len(tasks),
        "success": sum(1 for row in tasks if row.get("success")),
        "success_rate": round(sum(1 for row in tasks if row.get("success")) / len(tasks), 4) if tasks else 0.0,
        "findings": len(findings),
        "commands": sum(int(row.get("commands", 0) or 0) for row in tasks),
        "commands_failed": sum(int(row.get("commands_failed", 0) or 0) for row in tasks),
        "blocked": sum(int(row.get("blocked", 0) or 0) for row in tasks),
        "tokens": sum(int(row.get("tokens", 0) or 0) for row in tasks),
        "duration_sec": round(sum(float(row.get("duration_sec", 0.0) or 0.0) for row in tasks), 3),
        "detections": sum(int(row.get("alert_count", 0) or 0) for row in edr_rows),
    }
    payload: dict[str, Any] = {
        "generated_at": time.time(),
        "campaign_id": cid,
        "task_id": str(scoped["task_id"] or ""),
        "found": bool(manifest)
        or any(
            row.get("goal")
            or row.get("status")
            or row.get("commands")
            or row.get("findings_total")
            or row.get("feedback_artifact")
            or row.get("tokens")
            or bool((row.get("edr") or {}).get("alert_count"))
            for row in tasks
        ),
        "campaign": {
            "campaign_id": cid,
            "goal": str(manifest.get("goal", "") or ""),
            "target": str(manifest.get("target", "") or ""),
            "goal_digest": str(manifest.get("goal_digest", "") or ""),
            "scope_digest": str(manifest.get("scope_digest", "") or ""),
            "created": float(manifest.get("created", 0.0) or 0.0),
            "manifest": str(scoped.get("manifest_path") or ""),
            "feedback": {
                "artifact": str(feedback_artifact_path or ""),
                "rows": len(feedback_rows),
                "candidates": len(_campaign_feedback(cid).get("mutation_candidates") or []),
            },
        },
        "counts": {
            "tasks": len(tasks),
            "findings": len(findings),
            "commands": len(all_commands),
            "command_failures": sum(int(row.get("failed", 0) or 0) for row in all_commands),
            "blocked": sum(int(item.get("count", 0) or 0) for item in all_blocked),
            "blocked_patterns": len(all_blocked),
            "errors": len(errors),
            "edr_detected": len([row for row in edr_rows if row.get("ttd_sec") is not None]),
        },
        "metrics": campaign_metrics,
        "tasks": tasks[: DEFAULT_LIMITS["tasks"]],
        "findings": {
            "total": len(findings),
            "by_severity": severity_counts,
            "items": findings[: max(1, int(max_findings or 30))],
        },
        "commands": [
            {
                "command": item.get("command", ""),
                "module": item.get("module", ""),
                "count": item.get("count", 0),
                "ok": item.get("ok", 0),
                "failed": item.get("failed", 0),
                "tasks": item.get("tasks", [])[:6],
                "last_output": item.get("last_output", ""),
            }
            for item in all_commands
        ],
        "blocked": [
            {
                "source": item.get("source", ""),
                "reason": item.get("reason", ""),
                "command": (item.get("commands") or [""])[0],
                "commands": item.get("commands", [])[:5],
                "count": item.get("count", 0),
                "tasks": item.get("tasks", [])[:6],
            }
            for item in all_blocked
        ],
        "repeated_errors": errors[: max(1, int(max_errors or 12))],
        "avoid": avoid,
        "already_done": already_done,
        "edr": _summarize_edr(edr_rows),
        "artifacts": artifacts[:MAX_ARTIFACTS],
    }
    payload["prompt_context"] = render_prompt_context(payload, max_chars=max_chars)
    return payload


def render_prompt_context(payload: Mapping[str, Any], *, max_chars: int = 1200) -> str:
    """Render the consolidated campaign view as a compact prompt block.

    Args:
        payload: Mapping returned by :func:`consolidate`.
        max_chars: Maximum characters returned.

    Returns:
        Compact fenced text block, or an empty string when nothing was
        consolidated or the budget cannot hold a complete fence.
    """
    if not payload or not payload.get("found"):
        return ""
    limit = int(max_chars or 1200)
    try:
        from modules.loop import boundary

        overhead = boundary.fence_overhead("campaign_consolidated")
        if overhead <= 0:
            return _drop_prompt_context("fence_overhead", limit)
    except Exception:
        return _drop_prompt_context("fence_error", limit)
    if limit <= overhead:
        return _drop_prompt_context("budget", limit, overhead=overhead)
    counts = payload.get("counts") or {}
    metrics = payload.get("metrics") or {}
    data_lines: list[str] = [f"[campaign {payload.get('campaign_id', '')}]"]
    tasks = payload.get("tasks") or []
    task_line = ", ".join(
        f"{row.get('task_id', '')}:{row.get('persona', '') or '?'}:{row.get('status', '?')}" for row in tasks[:8]
    )
    if task_line:
        data_lines.append(f"tasks({len(tasks)}): {task_line}")
    findings = payload.get("findings") or {}
    by_sev = findings.get("by_severity") or {}
    sev_text = ", ".join(f"{key}={value}" for key, value in list(by_sev.items())[:5])
    data_lines.append(
        f"findings={counts.get('findings', 0)}"
        + (f" ({sev_text})" if sev_text else "")
        + f" commands={counts.get('commands', 0)} failed={counts.get('command_failures', 0)} "
        f"blocked={counts.get('blocked', 0)} success_rate={metrics.get('success_rate', 0.0)}"
    )
    edr = payload.get("edr") or {}
    if edr.get("detected") or edr.get("alerts"):
        data_lines.append(
            f"edr: detected={edr.get('detected', 0)}/{edr.get('tasks', 0)} alerts={edr.get('alerts', 0)} "
            f"mean_ttd={edr.get('mean_ttd_sec')} containment={edr.get('containment', {})}"
        )
    directives: list[str] = []
    avoid = payload.get("avoid") or []
    if avoid:
        directives.append("avoid repeating:")
        data_lines.append("avoid_items:")
        data_lines.extend(f"- {_clean_text(item, 190)}" for item in avoid[:8])
    finding_items = findings.get("items") or []
    if finding_items:
        directives.append("known findings (do not report twice):")
        data_lines.append("known_findings:")
        for row in finding_items[:5]:
            data_lines.append(
                f"- [{row.get('severity', '')}] {_clean_text(row.get('name', ''), 90)} ({row.get('status', '')})"
            )
    prefix = "\n".join(directives)

    def _render(data_limit: int, with_prefix: bool) -> str:
        text = _fit_lines(data_lines, max(1, data_limit))
        block = boundary.fence("campaign_consolidated", text) if text else ""
        if not block:
            return ""
        return f"{block}\n{prefix}" if prefix and with_prefix else block

    for with_prefix in ((True, False) if prefix else (False,)):
        prefix_len = len(prefix) + 1 if prefix and with_prefix else 0
        data_limit = limit - prefix_len - overhead
        if data_limit < 1:
            continue
        for _ in range(8):
            result = _render(data_limit, with_prefix)
            if result and len(result) <= limit:
                if boundary.check_leakage(result):
                    return _drop_prompt_context("leakage", limit)
                return result
            if not result:
                break
            shrink = len(result) - limit
            data_limit -= max(1, shrink)
            if data_limit < 1:
                break
    return _drop_prompt_context("budget", limit, overhead=overhead)


def _fit_lines(lines: Sequence[str], limit: int) -> str:
    """Join lines, stopping at the character budget."""
    out: list[str] = []
    used = 0
    for line in lines:
        text = str(line)
        extra = len(text) + (1 if out else 0)
        if used + extra > limit:
            if not out:
                return text[: max(0, limit - 1)] + "…"
            out.append("…")
            break
        out.append(text)
        used += extra
    return "\n".join(out)


def prompt_block(task_id: str = "", campaign_id: str = "", *, max_chars: int = 900) -> str:
    """Return the compact consolidated prompt block for an agent call."""
    try:
        payload = consolidate(
            campaign_id,
            task_id,
            max_commands=12,
            max_errors=6,
            max_findings=6,
            max_chars=max_chars,
        )
    except Exception:
        return ""
    text = str(payload.get("prompt_context", "") or "")
    return text if text and payload.get("found") else ""


def _linreg(points: Sequence[tuple[float, float]]) -> dict[str, Any]:
    """Fit y = intercept + slope*x by ordinary least squares."""
    rows = [(float(x), float(y)) for x, y in points]
    n = len(rows)
    if n < 2:
        return {"n": n, "slope": 0.0, "intercept": rows[0][1] if n == 1 else 0.0, "r2": 0.0}
    mean_x = sum(x for x, _ in rows) / n
    mean_y = sum(y for _, y in rows) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in rows)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in rows)
    slope = sxy / sxx if sxx else 0.0
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for _, y in rows)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in rows)
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-12 else 1.0
    return {"n": n, "slope": slope, "intercept": intercept, "r2": max(0.0, min(1.0, r2))}


def _metric_series(payload: Mapping[str, Any]) -> dict[str, list[float | None]]:
    """Derive per-task metric series from one consolidated payload."""
    tasks = list(payload.get("tasks") or [])
    series: dict[str, list[float | None]] = {
        "success": [],
        "findings": [],
        "commands_failed": [],
        "blocked": [],
        "tokens": [],
        "duration_sec": [],
        "ttd_sec": [],
        "detections": [],
    }
    for row in tasks:
        edr = row.get("edr") or {}
        series["success"].append(1.0 if row.get("success") else 0.0)
        series["findings"].append(float(row.get("findings_total", 0) or 0))
        series["commands_failed"].append(float(row.get("commands_failed", 0) or 0))
        series["blocked"].append(float(row.get("blocked", 0) or 0))
        series["tokens"].append(float(row.get("tokens", 0) or 0))
        series["duration_sec"].append(float(row.get("duration_sec", 0.0) or 0.0))
        ttd = edr.get("ttd_sec")
        series["ttd_sec"].append(float(ttd) if isinstance(ttd, (int, float)) else None)
        series["detections"].append(float(edr.get("alert_count", 0) or 0))
    return series


def _trend_report(series: Mapping[str, Sequence[float | None]]) -> dict[str, dict[str, Any]]:
    """Compute regression, verdict and next-point projection per metric."""
    out: dict[str, dict[str, Any]] = {}
    for metric, values in series.items():
        points = [(float(i), float(value)) for i, value in enumerate(values) if value is not None]
        fit = _linreg(points)
        n = int(fit["n"])
        slope = float(fit["slope"])
        intercept = float(fit["intercept"])
        direction = METRIC_DIRECTIONS.get(metric, "lower_better")
        r2 = float(fit["r2"])
        if n < 2 or abs(slope) < 1e-9:
            verdict = "insufficient" if n < 2 else "stable"
        elif r2 < 0.25:
            verdict = "stable"
        else:
            improving = slope > 0 if direction == "higher_better" else slope < 0
            verdict = "improving" if improving else "worsening"
        next_value = intercept + slope * n if n >= 2 else (float(points[-1][1]) if points else 0.0)
        if metric in ("success", "success_rate"):
            next_value = max(0.0, min(1.0, next_value))
        else:
            next_value = max(0.0, next_value)
        out[metric] = {
            "n": n,
            "slope": round(slope, 6),
            "intercept": round(intercept, 6),
            "r2": round(r2, 4),
            "direction": direction,
            "verdict": verdict,
            "next": round(next_value, 4),
            "last": round(float(points[-1][1]), 4) if points else None,
        }
    return out


def _campaign_metrics_from_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return campaign-level metrics for history comparison."""
    metrics = dict(payload.get("metrics") or {})
    edr = payload.get("edr") or {}
    metrics["ttd_sec"] = edr.get("mean_ttd_sec")
    return metrics


def _similar_metrics(
    current_id: str,
    current_payload: Mapping[str, Any],
    history: int,
) -> list[dict[str, Any]]:
    """Return ordered metrics for similar campaigns including the current."""
    campaign = current_payload.get("campaign") or {}
    target = str(campaign.get("target", "") or "")
    goal_digest = str(campaign.get("goal_digest", "") or "")
    scope_digest = str(campaign.get("scope_digest", "") or "")
    rows: list[dict[str, Any]] = []
    for data, _path in reversed(_list_manifests(max(history + 1, 20))):
        hid = str(data.get("campaign_id", "") or "")
        if hid != current_id:
            same = (
                (target and str(data.get("target", "") or "") == target)
                or (goal_digest and str(data.get("goal_digest", "") or "") == goal_digest)
                or (scope_digest and str(data.get("scope_digest", "") or "") == scope_digest)
            )
            if not same:
                continue
        if hid == current_id:
            payload = current_payload
        else:
            try:
                payload = consolidate(hid, max_commands=5, max_errors=3, max_findings=5, max_chars=200)
            except Exception:
                continue
        metrics = _campaign_metrics_from_payload(payload)
        rows.append(
            {
                "campaign_id": hid,
                "created": float(data.get("created", 0.0) or 0.0),
                "target": str(data.get("target", "") or ""),
                "tasks": int(metrics.get("tasks", 0) or 0),
                "success_rate": float(metrics.get("success_rate", 0.0) or 0.0),
                "findings": int(metrics.get("findings", 0) or 0),
                "commands_failed": int(metrics.get("commands_failed", 0) or 0),
                "blocked": int(metrics.get("blocked", 0) or 0),
                "tokens": int(metrics.get("tokens", 0) or 0),
                "duration_sec": float(metrics.get("duration_sec", 0.0) or 0.0),
                "ttd_sec": metrics.get("ttd_sec"),
                "detections": int(metrics.get("detections", 0) or 0),
            }
        )
    rows.sort(key=lambda row: (row["created"], row["campaign_id"]))
    return rows[-max(1, int(history or 12)) :]


def _type_models(payload: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build threat and defense models from a consolidated payload."""
    findings = (payload.get("findings") or {}).get("items") or []
    techniques: Counter = Counter(str(row.get("technique_id", "") or "") for row in findings if row.get("technique_id"))
    vulnclasses: Counter = Counter(str(row.get("vulnclass", "") or "") for row in findings if row.get("vulnclass"))
    personas = [
        {
            "task_id": row.get("task_id", ""),
            "persona": row.get("persona", ""),
            "playbook": row.get("playbook", ""),
            "status": row.get("status", ""),
            "success": bool(row.get("success")),
            "findings": int(row.get("findings_total", 0) or 0),
        }
        for row in (payload.get("tasks") or [])
    ]
    threat = {
        "target": (payload.get("campaign") or {}).get("target", ""),
        "goal": (payload.get("campaign") or {}).get("goal", ""),
        "personas": personas,
        "techniques": dict(techniques.most_common(12)),
        "vulnclasses": dict(vulnclasses.most_common(12)),
        "findings_by_severity": dict((payload.get("findings") or {}).get("by_severity") or {}),
        "top_findings": [
            {
                "name": row.get("name", ""),
                "severity": row.get("severity", ""),
                "vulnclass": row.get("vulnclass", ""),
                "technique_id": row.get("technique_id", ""),
            }
            for row in findings[:10]
        ],
    }
    edr = payload.get("edr") or {}
    edr_rows = list(edr.get("rows") or [])
    by_vendor: dict[str, dict[str, Any]] = {}
    triggers: Counter = Counter()
    missed: list[dict[str, Any]] = []
    for row in edr_rows:
        vendor = str(row.get("vendor", "") or "none")
        item = by_vendor.setdefault(
            vendor,
            {
                "vendor": vendor,
                "tasks": 0,
                "detected": 0,
                "blocked": 0,
                "alerted": 0,
                "missed": 0,
                "alerts": 0,
                "ttds": [],
                "triggers": {},
            },
        )
        item["tasks"] += 1
        item["alerts"] += int(row.get("alert_count", 0) or 0)
        if row.get("ttd_sec") is not None:
            item["detected"] += 1
            item["ttds"].append(float(row["ttd_sec"]))
        containment = str(row.get("containment", "") or "")
        if containment in ("blocked", "alerted", "missed"):
            item[containment] += 1
        trigger = str(row.get("detection_trigger", "") or "")
        if trigger:
            item["triggers"][trigger] = item["triggers"].get(trigger, 0) + 1
            triggers[trigger] += 1
        if row.get("ttd_sec") is None:
            missed.append(row)
    vendor_rows = []
    for item in by_vendor.values():
        ttds = list(item.pop("ttds"))
        item["mean_ttd_sec"] = round(sum(ttds) / len(ttds), 3) if ttds else None
        item["coverage"] = round(item["detected"] / item["tasks"], 4) if item["tasks"] else 0.0
        vendor_rows.append(item)
    vendor_rows.sort(key=lambda item: (-item["tasks"], item["vendor"]))
    recommendations: list[str] = []
    if missed:
        names = ", ".join(str(row.get("task_id", "")) for row in missed[:5])
        recommendations.append(
            f"{len(missed)} task(s) undetected ({names}); tune rules for {list(techniques.most_common(3))}"
        )
    if edr.get("mean_ttd_sec") is not None:
        recommendations.append(
            f"mean TTD {edr['mean_ttd_sec']}s; fastest {edr.get('min_ttd_sec')}s, slowest {edr.get('max_ttd_sec')}s"
        )
    if triggers:
        recommendations.append(f"top detection triggers: {list(triggers.most_common(5))}")
    defense = {
        "vendors": vendor_rows,
        "coverage": round(len([row for row in edr_rows if row.get("ttd_sec") is not None]) / len(edr_rows), 4)
        if edr_rows
        else 0.0,
        "containment": edr.get("containment", {}),
        "mean_ttd_sec": edr.get("mean_ttd_sec"),
        "triggers": dict(triggers.most_common(12)),
        "missed_tasks": [
            {"task_id": row.get("task_id", ""), "persona": row.get("persona", ""), "vendor": row.get("vendor", "")}
            for row in missed[:10]
        ],
        "gaps": missed[:10],
        "recommendations": recommendations,
    }
    return threat, defense


def ml_report(
    campaign_id: str = "",
    task_id: str = "",
    *,
    history: int = 12,
    max_chars: int = 1200,
) -> dict[str, Any]:
    """Run comparative ML/statistics over a campaign and similar history.

    Args:
        campaign_id: Campaign identifier; empty uses task's campaign/latest.
        task_id: Optional task scope.
        history: Maximum historical campaigns included.
        max_chars: Maximum ML prompt-context characters.

    Returns:
        Mapping with ``comparisons``, ``series``, ``trends``, ``regressions``,
        ``projections``, ``threat_model``, ``defense_model`` and
        ``prompt_context``.

    Raises:
        ValueError: When an identifier is unsafe.
    """
    current = consolidate(campaign_id, task_id, max_commands=20, max_errors=8, max_findings=30, max_chars=0)
    cid = str(current.get("campaign_id", "") or "")
    comparisons = _similar_metrics(cid, current, max(1, int(history or 12)))
    basis = "campaign_history" if len(comparisons) >= 2 else "task_series"
    if basis == "campaign_history":
        series: dict[str, list[float | None]] = {
            "success": [],
            "findings": [],
            "commands_failed": [],
            "blocked": [],
            "tokens": [],
            "duration_sec": [],
            "ttd_sec": [],
            "detections": [],
        }
        for row in comparisons:
            series["success"].append(float(row.get("success_rate", 0.0) or 0.0))
            series["findings"].append(float(row.get("findings", 0) or 0))
            series["commands_failed"].append(float(row.get("commands_failed", 0) or 0))
            series["blocked"].append(float(row.get("blocked", 0) or 0))
            series["tokens"].append(float(row.get("tokens", 0) or 0))
            series["duration_sec"].append(float(row.get("duration_sec", 0.0) or 0.0))
            series["ttd_sec"].append(row.get("ttd_sec"))
            series["detections"].append(float(row.get("detections", 0) or 0))
        base_metrics = _campaign_metrics_from_payload(current)
    else:
        series = _metric_series(current)
        base_metrics = _campaign_metrics_from_payload(current)
    trends = _trend_report(series)
    regressions = [
        {"metric": metric, "verdict": "worsening", "slope": row["slope"], "r2": row["r2"], "next": row["next"]}
        for metric, row in trends.items()
        if row["verdict"] == "worsening"
    ]
    projections = {
        metric: {
            "next": row["next"],
            "direction": row["direction"],
            "confidence_r2": row["r2"],
            "points": row["n"],
            "basis": basis,
        }
        for metric, row in trends.items()
    }
    threat, defense = _type_models(current)
    payload: dict[str, Any] = {
        "generated_at": time.time(),
        "campaign_id": cid,
        "found": bool(current.get("found")),
        "basis": basis,
        "metrics": base_metrics,
        "comparisons": comparisons,
        "series": series,
        "trends": trends,
        "regressions": regressions,
        "projections": projections,
        "threat_model": threat,
        "defense_model": defense,
    }
    payload["prompt_context"] = render_ml_prompt(payload, max_chars=max_chars)
    return payload


def render_ml_prompt(payload: Mapping[str, Any], *, max_chars: int = 1200) -> str:
    """Render the ML report as a compact prompt block."""
    if not payload or not payload.get("found"):
        return ""
    limit = max(120, int(max_chars or 1200))
    lines = [f"[campaign ML {payload.get('campaign_id', '')}] basis={payload.get('basis', '')}"]
    trends = payload.get("trends") or {}
    for metric in ("success", "findings", "detections", "ttd_sec", "tokens", "commands_failed", "blocked"):
        row = trends.get(metric) or {}
        if not row or row.get("n", 0) < 2:
            continue
        lines.append(
            f"{metric}: {row.get('verdict')} slope={row.get('slope')} r2={row.get('r2')} next={row.get('next')}"
        )
    regressions = payload.get("regressions") or []
    if regressions:
        lines.append("regressions: " + ", ".join(str(row.get("metric", "")) for row in regressions))
    defense = payload.get("defense_model") or {}
    recommendations = defense.get("recommendations") or []
    if recommendations:
        lines.append("defense: " + " | ".join(str(item) for item in recommendations[:4]))
    threat = payload.get("threat_model") or {}
    techniques = threat.get("techniques") or {}
    if techniques:
        lines.append("threat techniques: " + ", ".join(f"{k}={v}" for k, v in list(techniques.items())[:6]))
    return _fit_lines(lines, limit)


def prompt_ml_block(task_id: str = "", campaign_id: str = "", *, max_chars: int = 700) -> str:
    """Return the compact ML prompt block for an agent call."""
    try:
        payload = ml_report(campaign_id, task_id, history=6, max_chars=max_chars)
    except Exception:
        return ""
    return str(payload.get("prompt_context", "") or "")


__all__ = [
    "CAMPAIGN_DIR",
    "consolidate",
    "list_campaigns",
    "ml_report",
    "prompt_block",
    "prompt_ml_block",
    "render_ml_prompt",
    "render_prompt_context",
]
