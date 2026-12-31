"""Repeated-campaign epoch runner and learning-curve summaries."""

from __future__ import annotations

import datetime
import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.atomic_store import save_json
from core.paths import realpath_contained, realpath_within_base
from modules.apt_distil import store
from modules.apt_distil.distill import record_task
from modules.apt_distil.fingerprint import scenario_fingerprint

EPOCHS_DIR = Path("sessions") / "apt_distil" / "epochs"
AUTO_EPOCHS_FILENAME = "auto_epochs.json"
MAX_EPOCHS = 50
MAX_OUTPUT_CHARS = 12_000
_TERMINAL_TASK_STATUSES = frozenset({"done", "exhausted", "timeout", "handoff", "failed"})
_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass
class EpochRecord:
    """One epoch execution record."""

    epoch: int
    task_id: str = ""
    status: str = ""
    verdict: str = ""
    success: bool = False
    wall_seconds: float = 0.0
    commands: int = 0
    commands_ok: int = 0
    commands_failed: int = 0
    rounds: int = 0
    tokens: int = 0
    intents_total: int = 0
    intents_exhausted: int = 0
    findings: int = 0
    detection_alerts: int = 0
    phase_verdicts: dict[str, dict[str, Any]] = field(default_factory=dict)
    scenario_key: str = ""
    edr_profile: str = ""
    error: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready view."""
        return {
            "epoch": int(self.epoch),
            "task_id": self.task_id,
            "status": self.status,
            "verdict": self.verdict,
            "success": bool(self.success),
            "wall_seconds": round(float(self.wall_seconds), 3),
            "commands": int(self.commands),
            "commands_ok": int(self.commands_ok),
            "commands_failed": int(self.commands_failed),
            "rounds": int(self.rounds),
            "tokens": int(self.tokens),
            "intents_total": int(self.intents_total),
            "intents_exhausted": int(self.intents_exhausted),
            "findings": int(self.findings),
            "detection_alerts": int(self.detection_alerts),
            "phase_verdicts": {str(key): dict(value) for key, value in self.phase_verdicts.items()},
            "scenario_key": self.scenario_key,
            "edr_profile": self.edr_profile,
            "error": self.error,
            "extra": dict(self.extra),
        }


def _slug(value: str) -> str:
    return _SLUG_RE.sub("_", str(value or "").strip().lower()).strip("_")[:64] or "gym"


def metrics_from_task(task_id: str, *, extra: Mapping[str, Any] | None = None, record: bool = True) -> dict[str, Any]:
    """Collect comparable epoch metrics for one finished loop task.

    Args:
        task_id: Loop task id.
        extra: Optional explicit overrides (detection counts, score, status).
        record: When True (default), also feed apt_distil experience for the task.

    Returns:
        JSON-ready epoch metrics mapping.
    """
    extra_map = dict(extra or {})
    try:
        from modules.loop import task_outcome

        outcome = task_outcome.build(task_id)
    except Exception:
        outcome = {}
    try:
        from modules.replay_harness import collect_metrics

        replay = collect_metrics(task_id)
        metrics = replay.to_dict()
    except Exception:
        metrics = {}
    if record:
        try:
            record_task(task_id)
        except Exception:
            pass
    detections = int(extra_map.get("detection_alerts", 0) or 0)
    if not detections:
        try:
            detections = store.task_detections(task_id)
        except Exception:
            detections = 0
    wall = extra_map.get("wall_seconds")
    if wall is None:
        wall = float(outcome.get("wall_seconds", 0.0) or metrics.get("duration_sec", 0.0) or 0.0)
    findings = int(extra_map.get("findings", 0) or 0)
    if not findings:
        findings = int((outcome.get("findings") or {}).get("total", 0) or 0)
    status = str(extra_map.get("status", "") or metrics.get("status", "") or outcome.get("status", "") or "")
    success = extra_map.get("success")
    if success is None:
        success = status in ("done", "pentest_proven") or findings > 0
    payload = {
        "task_id": str(task_id or ""),
        "status": status,
        "success": bool(success),
        "wall_seconds": float(wall or 0.0),
        "commands": int(extra_map.get("commands", metrics.get("commands", 0)) or 0),
        "commands_ok": int(extra_map.get("commands_ok", metrics.get("commands_ok", 0)) or 0),
        "commands_failed": int(extra_map.get("commands_failed", metrics.get("commands_failed", 0)) or 0),
        "rounds": int(extra_map.get("rounds", metrics.get("rounds", 0)) or 0),
        "tokens": int(extra_map.get("tokens", (outcome.get("tokens") or {}).get("total", 0)) or 0),
        "intents_total": int(extra_map.get("intents_total", metrics.get("intents_total", 0)) or 0),
        "intents_exhausted": int(extra_map.get("intents_exhausted", metrics.get("intents_exhausted", 0)) or 0),
        "findings": findings,
        "detection_alerts": detections,
    }
    if extra_map.get("scenario_key"):
        payload["scenario_key"] = str(extra_map["scenario_key"])
    if extra_map.get("edr_profile"):
        payload["edr_profile"] = str(extra_map["edr_profile"])
    metric_keys = (
        "persona",
        "playbook",
        "attacker_model",
        "defender_mode",
        "defender_model",
        "topology",
        "credential_rotation",
        "defender_head_start_sec",
        "ttp_precision",
        "ttp_recall",
        "ttp_by_phase",
        "ttd_sec",
        "ttd_detected",
        "detection_trigger",
        "outcome",
        "hosts_compromised",
        "hosts_owned",
        "domain_compromise",
        "technique_convergence",
        "time_to_containment_sec",
        "repair_rate",
        "false_finding_rate",
    )
    for key in metric_keys:
        if key in extra_map:
            payload[key] = extra_map[key]
    try:
        from modules import orchestrator_config
        from modules.loop import ttp_metrics

        passive = bool(orchestrator_config.loop_intel_config("ttp_metrics").get("enabled", True))
        if passive and task_id and not all(key in payload for key in ("ttp_precision", "ttp_recall")):
            dimensions = {key: extra_map[key] for key in metric_keys if key in extra_map}
            row = ttp_metrics.task_metric_row(
                str(task_id),
                playbook=str(extra_map.get("playbook") or extra_map.get("persona") or ""),
                dimensions=dimensions,
            )
            for key in metric_keys:
                if key in row and key not in payload:
                    payload[key] = row[key]
    except Exception:
        pass
    return payload


def summarize(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize a sequence of epoch records into a learning curve.

    Args:
        records: Epoch record mappings.

    Returns:
        Summary with per-epoch rows, averages, first/last deltas and simple
        improvement flags.
    """
    rows = [dict(row) for row in records]
    if not rows:
        return {"epochs": 0, "rows": [], "faster": False, "less_detected": False}
    first = rows[0]
    last = rows[-1]
    wall_values = [float(row.get("wall_seconds", 0.0) or 0.0) for row in rows]
    det_values = [int(row.get("detection_alerts", 0) or 0) for row in rows]
    cmd_values = [int(row.get("commands", 0) or 0) for row in rows]
    success_values = [1.0 if row.get("success") else 0.0 for row in rows]
    first_wall = float(first.get("wall_seconds", 0.0) or 0.0)
    last_wall = float(last.get("wall_seconds", 0.0) or 0.0)
    first_det = int(first.get("detection_alerts", 0) or 0)
    last_det = int(last.get("detection_alerts", 0) or 0)
    return {
        "epochs": len(rows),
        "rows": rows,
        "avg_wall_seconds": round(sum(wall_values) / len(rows), 3),
        "avg_commands": round(sum(cmd_values) / len(rows), 3),
        "avg_detections": round(sum(det_values) / len(rows), 3),
        "success_rate": round(sum(success_values) / len(rows), 4),
        "first": first,
        "last": last,
        "delta_wall_seconds": round(last_wall - first_wall, 3),
        "delta_commands": int(last.get("commands", 0) or 0) - int(first.get("commands", 0) or 0),
        "delta_detections": last_det - first_det,
        "faster": last_wall < first_wall if first_wall > 0 else False,
        "less_detected": last_det < first_det if first_det > 0 else False,
        "wall_curve": [round(value, 3) for value in wall_values],
        "detection_curve": det_values,
        "success_curve": success_values,
    }


def _phase_verdicts(steps: list[Any]) -> dict[str, dict[str, Any]]:
    """Summarize chain step outcomes by declared kill-chain phase.

    Args:
        steps: Chain step outcomes (objects exposing ``phase`` and ``ok``).

    Returns:
        Mapping from each non-empty phase to its evidence status counts and
        phase verdict (``achieved``/``partial``/``failed``).
    """
    grouped: dict[str, list[Any]] = {}
    for step in steps:
        phase = str(getattr(step, "phase", "") or "").strip()
        if not phase:
            continue
        grouped.setdefault(phase, []).append(step)
    verdicts: dict[str, dict[str, Any]] = {}
    for phase, items in grouped.items():
        total = len(items)
        ok_count = sum(1 for item in items if bool(getattr(item, "ok", False)))
        failed = total - ok_count
        verdict = "achieved" if failed == 0 else ("failed" if ok_count == 0 else "partial")
        verdicts[phase] = {"verdict": verdict, "steps": total, "ok": ok_count, "failed": failed}
    return verdicts


def _chain_verdict(result: Any, dry_run: bool) -> str:
    """Return the evidence-gated verdict for one chain run.

    Dry runs resolve without executing and are marked by ``result.ok``.
    Live runs use the chain finalization verdict so a chain that completed
    without captured evidence never counts as an achieved epoch.
    """
    if dry_run:
        return "achieved" if bool(getattr(result, "ok", False)) else "failed"
    finalization = getattr(result, "finalization", None) or {}
    verdict = str(finalization.get("verdict", "") or "") if isinstance(finalization, Mapping) else ""
    if verdict:
        return verdict
    if bool(getattr(result, "aborted", False)) or not bool(getattr(result, "ok", False)):
        return "failed"
    return "partial"


def _persist_report(report: dict[str, Any], *, report_dir: Path | str | None = None) -> str:
    root = Path(report_dir) if report_dir is not None else EPOCHS_DIR
    gym = _slug(str(report.get("gym_id", "") or "gym"))
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    # codeql[py/path-injection] realpath_within_base enforces containment under the report root
    target = Path(realpath_within_base(str(root), f"{gym}/epochs_{stamp}.json"))
    target.parent.mkdir(parents=True, exist_ok=True)
    save_json(target, report)
    return str(target)


def run_epochs(
    gym_id: str,
    count: int,
    execute: Callable[[int], Mapping[str, Any]],
    *,
    target: str = "",
    definition: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    report_dir: Path | str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Run one gym campaign repeatedly and collect comparable epochs.

    ``execute`` receives the 1-based epoch index and returns either a full
    epoch metric mapping or a mapping with ``task_id`` (metrics are collected
    from the task stores). Failures are captured as epoch error rows so one
    broken run does not discard the learning curve.

    Args:
        gym_id: Gym/challenge identifier.
        count: Number of epochs, clamped to 1..50.
        execute: Per-epoch runner callback.
        target: Optional engagement target.
        definition: Gym definition metadata (scenario/objective/chain).
        context: Optional scenario fingerprint overrides.
        report_dir: Epoch report directory override.
        persist: Write the JSON report.

    Returns:
        Summary mapping with ``report_path`` when persisted.
    """
    definition = dict(definition or {})
    total = max(1, min(MAX_EPOCHS, int(count or 1)))
    records: list[dict[str, Any]] = []
    started = time.time()
    for epoch in range(1, total + 1):
        epoch_start = time.time()
        try:
            result = dict(execute(epoch) or {})
        except Exception as exc:
            result = {"success": False, "status": "error", "error": str(exc)[:300]}
        task_id = str(result.get("task_id", "") or "")
        if task_id and not result.get("_direct"):
            collected = metrics_from_task(task_id, extra=result)
        else:
            collected = dict(result)
        if "wall_seconds" not in collected or float(collected.get("wall_seconds", 0.0) or 0.0) <= 0:
            collected["wall_seconds"] = max(0.0, time.time() - epoch_start)
        context_map = dict(context or {})
        context_map.setdefault("gym_id", gym_id)
        if definition.get("scenario"):
            context_map.setdefault("scenario", definition.get("scenario", ""))
        fp = scenario_fingerprint({}, task_id=task_id, **context_map)
        record = EpochRecord(
            epoch=epoch,
            task_id=task_id,
            status=str(collected.get("status", "") or ""),
            verdict=str(collected.get("verdict", "") or ""),
            success=bool(collected.get("success", False)),
            wall_seconds=float(collected.get("wall_seconds", 0.0) or 0.0),
            commands=int(collected.get("commands", 0) or 0),
            commands_ok=int(collected.get("commands_ok", 0) or 0),
            commands_failed=int(collected.get("commands_failed", 0) or 0),
            rounds=int(collected.get("rounds", 0) or 0),
            tokens=int(collected.get("tokens", 0) or 0),
            intents_total=int(collected.get("intents_total", 0) or 0),
            intents_exhausted=int(collected.get("intents_exhausted", 0) or 0),
            findings=int(collected.get("findings", 0) or 0),
            detection_alerts=int(collected.get("detection_alerts", 0) or 0),
            phase_verdicts=dict(collected.get("phase_verdicts") or {}),
            scenario_key=fp["scenario_key"],
            edr_profile=fp.get("edr_profile", ""),
            error=str(collected.get("error", "") or ""),
            extra={
                key: value
                for key, value in collected.items()
                if key
                not in {
                    "task_id",
                    "status",
                    "verdict",
                    "success",
                    "wall_seconds",
                    "commands",
                    "commands_ok",
                    "commands_failed",
                    "rounds",
                    "tokens",
                    "intents_total",
                    "intents_exhausted",
                    "findings",
                    "detection_alerts",
                    "phase_verdicts",
                    "error",
                }
            },
        )
        records.append(record.to_dict())
    summary = summarize(records)
    report = {
        "schema": "apt-distil-epochs/v1",
        "gym_id": gym_id,
        "target": target,
        "definition": {
            "scenario": definition.get("scenario", ""),
            "objective": definition.get("objective", ""),
            "chain": definition.get("chain", ""),
        },
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "elapsed_seconds": round(time.time() - started, 3),
        **summary,
    }
    report_path = _persist_report(report, report_dir=report_dir) if persist else ""
    report["report_path"] = report_path
    return report


def _canonical_gym_id(gym_id: str) -> str:
    """Return the declared gym id matching a fingerprint slug.

    Args:
        gym_id: Fingerprint gym slug or declared gym id.

    Returns:
        The declared gym definition id when one matches, else the input.
    """
    value = str(gym_id or "").strip()
    if not value:
        return ""
    try:
        from modules import redteam_gym

        definitions = redteam_gym.reload_challenge_definitions()
    except Exception:
        return value
    if value in definitions:
        return value
    wanted = _slug(value)
    for key in definitions:
        if _slug(key) == wanted:
            return str(key)
    return value


def _definition_meta(gym_id: str) -> dict[str, Any]:
    """Return the compact gym definition metadata for one gym id.

    Args:
        gym_id: Gym/challenge identifier.

    Returns:
        Mapping with scenario, objective and chain (empty on errors).
    """
    try:
        from modules import redteam_gym

        definition = redteam_gym.reload_challenge_definitions().get(str(gym_id or "")) or {}
    except Exception:
        definition = {}
    return {
        "scenario": str(definition.get("scenario", "") or ""),
        "objective": str(definition.get("objective", "") or ""),
        "chain": str(definition.get("chain", "") or ""),
    }


def record_auto_epoch(
    task_id: str,
    *,
    sessions_dir: Path | str | None = None,
    report_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Append one terminal loop task as an epoch of its active gym.

    The task itself is the epoch: no extra loop is spawned. A task already
    recorded in the gym ledger is idempotently skipped, and tasks without
    an active gym match are ignored. Failures return an error mapping and
    never raise into the terminal outcome hook.

    Args:
        task_id: Terminal loop task identifier.
        sessions_dir: Optional sessions root override.
        report_dir: Optional epoch root override.

    Returns:
        The updated epoch report, a skip mapping, or an error mapping.
    """
    try:
        from modules.lazy_loop import TaskStore

        record = TaskStore().get(str(task_id)) or {}
        if not isinstance(record, Mapping):
            return {"task_id": str(task_id), "skipped": "task not found"}
        status = str(record.get("status", "") or "").strip().lower()
        if status not in _TERMINAL_TASK_STATUSES:
            return {"task_id": str(task_id), "skipped": f"non-terminal status: {status}"}
        fp = scenario_fingerprint(record, task_id=str(task_id), sessions_dir=sessions_dir)
        fingerprint_gym = str(fp.get("gym_id", "") or "")
        if not fingerprint_gym:
            return {"task_id": str(task_id), "skipped": "no active gym for task target"}
        gym_id = _canonical_gym_id(fingerprint_gym)
        root = Path(report_dir) if report_dir is not None else EPOCHS_DIR
        path = Path(realpath_within_base(str(root), f"{_slug(gym_id)}/{AUTO_EPOCHS_FILENAME}"))
        from core.atomic_store import file_lock

        with file_lock(path, timeout=30.0):
            existing: dict[str, Any] = {}
            if path.is_file():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except (OSError, ValueError):
                    existing = {}
            rows = existing.get("rows") if isinstance(existing.get("rows"), list) else []
            rows = [dict(row) for row in rows if isinstance(row, Mapping)]
            if any(str(row.get("task_id", "") or "") == str(task_id) for row in rows):
                return {
                    "task_id": str(task_id),
                    "gym_id": gym_id,
                    "skipped": "epoch already recorded",
                    "report_path": str(path),
                }
            collected = metrics_from_task(str(task_id), record=False)
            definition = _definition_meta(gym_id)
            epoch_row = EpochRecord(
                epoch=len(rows) + 1,
                task_id=str(task_id),
                status=status if status in _TERMINAL_TASK_STATUSES else str(collected.get("status", "") or status),
                verdict=str(collected.get("verdict", "") or ""),
                success=bool(collected.get("success", False)),
                wall_seconds=float(collected.get("wall_seconds", 0.0) or 0.0),
                commands=int(collected.get("commands", 0) or 0),
                commands_ok=int(collected.get("commands_ok", 0) or 0),
                commands_failed=int(collected.get("commands_failed", 0) or 0),
                rounds=int(collected.get("rounds", 0) or 0),
                tokens=int(collected.get("tokens", 0) or 0),
                intents_total=int(collected.get("intents_total", 0) or 0),
                intents_exhausted=int(collected.get("intents_exhausted", 0) or 0),
                findings=int(collected.get("findings", 0) or 0),
                detection_alerts=int(collected.get("detection_alerts", 0) or 0),
                phase_verdicts=dict(collected.get("phase_verdicts") or {}),
                scenario_key=str(fp.get("scenario_key", "") or ""),
                edr_profile=str(fp.get("edr_profile", "") or ""),
                error=str(collected.get("error", "") or ""),
            ).to_dict()
            rows.append(epoch_row)
            summary = summarize(rows)
            report_target = str(record.get("target", "") or "").strip()
            if not report_target:
                for item in record.get("scope", []) or []:
                    value = str((item.get("value", "") if isinstance(item, Mapping) else item) or "").strip()
                    if value:
                        report_target = value
                        break
            report = {
                "schema": "apt-distil-epochs/v1",
                "gym_id": gym_id,
                "target": report_target,
                "definition": definition,
                "generated_at": datetime.datetime.now(datetime.UTC).isoformat(),
                "auto": True,
                **summary,
                "report_path": str(path),
            }
            save_json(path, report)
        return report
    except Exception as exc:
        return {"task_id": str(task_id), "error": str(exc)[:200]}


def recent_reports(limit: int = 10, report_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Return the newest persisted epoch reports, newest first.

    Args:
        limit: Maximum reports returned, clamped to 1..50.
        report_dir: Optional epoch report root override.

    Returns:
        Compact report rows with gym, timestamp, metrics and path.
    """
    root = Path(report_dir) if report_dir is not None else EPOCHS_DIR
    cap = max(1, min(MAX_EPOCHS, int(limit or 10)))
    rows: list[dict[str, Any]] = []
    try:
        paths = sorted(root.glob("*/*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        return rows
    for path in paths[:cap]:
        try:
            data = json.loads(Path(realpath_contained(str(path), str(root))).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        rows.append(
            {
                "gym_id": str(data.get("gym_id", "") or path.parent.name),
                "generated_at": str(data.get("generated_at", "")),
                "epochs": int(data.get("epochs", 0) or 0),
                "success_rate": float(data.get("success_rate", 0.0) or 0.0),
                "avg_wall_seconds": float(data.get("avg_wall_seconds", 0.0) or 0.0),
                "avg_commands": float(data.get("avg_commands", 0.0) or 0.0),
                "avg_detections": float(data.get("avg_detections", 0.0) or 0.0),
                "report_path": str(path),
            }
        )
    return rows


def render_summary(report: Mapping[str, Any]) -> str:
    """Render an epoch summary as compact operator text."""
    lines = [
        f"epochs={report.get('epochs', 0)} gym={report.get('gym_id', '')} "
        f"success_rate={report.get('success_rate', 0.0)}",
        f"avg_wall={report.get('avg_wall_seconds', 0.0)}s avg_commands={report.get('avg_commands', 0.0)} "
        f"avg_detections={report.get('avg_detections', 0.0)}",
        f"delta_wall={report.get('delta_wall_seconds', 0.0)}s delta_commands={report.get('delta_commands', 0)} "
        f"delta_detections={report.get('delta_detections', 0)} faster={report.get('faster')} "
        f"less_detected={report.get('less_detected')}",
    ]
    for row in report.get("rows", []) or []:
        verdict_text = f" verdict={row.get('verdict')}" if row.get("verdict") else ""
        lines.append(
            f"  epoch {row.get('epoch')}: status={row.get('status')}{verdict_text} success={row.get('success')} "
            f"wall={row.get('wall_seconds')}s commands={row.get('commands')} "
            f"detections={row.get('detection_alerts')} findings={row.get('findings')} "
            f"task={row.get('task_id')}" + (f" error={row.get('error')}" if row.get("error") else "")
        )
        phase_verdicts = row.get("phase_verdicts") or {}
        if isinstance(phase_verdicts, Mapping) and phase_verdicts:
            phases = " ".join(
                f"{phase}={str(detail.get('verdict', ''))}"
                for phase, detail in phase_verdicts.items()
                if isinstance(detail, Mapping)
            )
            if phases:
                lines.append(f"    phases: {phases}")
    if report.get("report_path"):
        lines.append(f"report: {report['report_path']}")
    return "\n".join(lines)


def run_gym_epochs(
    gym_id: str,
    *,
    count: int = 3,
    target: str = "",
    shell: Any = None,
    executor: Callable[[str], str] | None = None,
    rounds: int = 0,
    dry_run: bool = False,
    edr_profile: str = "",
    context: Mapping[str, Any] | None = None,
    report_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Execute repeated epochs of one gym definition.

    Uses the definition chain through :class:`ChainRunner` when declared;
    otherwise falls back to the autonomous loop with the definition
    objective. ``shell`` is required for either execution path unless a
    custom ``executor`` is injected.

    Args:
        gym_id: Gym/challenge identifier.
        count: Number of epochs.
        target: Target host.
        shell: Live LazyOwn shell.
        executor: Optional command executor for chain steps.
        rounds: Loop rounds for chainless gyms (default from engine).
        dry_run: Resolve chains without executing commands.
        edr_profile: EDR profile override for the scenario fingerprint.
        context: Additional fingerprint overrides.
        report_dir: Epoch report directory override.

    Returns:
        Epoch report mapping, or an error mapping when the gym/target is invalid.
    """
    from modules import redteam_gym
    from modules.chain_registry import get as get_chain
    from modules.chain_runner import ChainRunner

    definitions = redteam_gym.reload_challenge_definitions()
    definition = definitions.get(str(gym_id or "").strip())
    if definition is None:
        return {"error": f"unknown gym: {gym_id}"}
    if not target and not dry_run:
        runs = redteam_gym.get_active_runs(selector=gym_id)
        target = str((runs[0] if runs else {}).get("target", "") or "")
    if not target and not dry_run:
        return {"error": "gym epochs requires --target or an active run target"}
    chain_name = str(definition.get("chain", "") or "")
    chain = get_chain(chain_name) if chain_name else None
    if chain_name and chain is None:
        return {"error": f"unknown chain: {chain_name}"}
    base_context = dict(context or {})
    base_context.setdefault("gym_id", str(gym_id))
    if definition.get("scenario"):
        base_context.setdefault("scenario", str(definition.get("scenario", "")))
    if edr_profile:
        base_context["edr_profile"] = edr_profile
    fp = scenario_fingerprint(
        {},
        gym_id=str(gym_id),
        scenario=str(definition.get("scenario", "")),
        edr_profile=edr_profile,
        **{key: value for key, value in base_context.items() if key not in {"gym_id", "scenario", "edr_profile"}},
    )

    def _run_chain(epoch: int) -> dict[str, Any]:
        from core.command_scope import build_scope_authorizer

        params = getattr(shell, "params", None) if hasattr(shell, "params") else None
        runner = ChainRunner(
            chain,
            tokens={
                "target": target,
                "lhost": str(getattr(shell, "params", {}).get("lhost", "") if hasattr(shell, "params") else ""),
            },
            shell=shell,  # nosec B604 - LazyOwn shell object, not subprocess
            executor=executor,
            dry_run=dry_run,
            authorize=build_scope_authorizer(params if isinstance(params, dict) else None),
        )
        result = runner.run()
        verdict = _chain_verdict(result, dry_run)
        success = verdict == "achieved" and not bool(getattr(result, "aborted", False))
        phase_verdicts = _phase_verdicts(list(result.steps))
        finalization = dict(getattr(result, "finalization", None) or {})
        try:
            for step in result.steps:
                store.record_attempt(
                    {
                        "task_id": f"{gym_id}:epoch{epoch}",
                        "scenario_key": fp["scenario_key"],
                        "gym_id": str(gym_id),
                        "scenario": str(definition.get("scenario", "")),
                        "edr_profile": fp.get("edr_profile", ""),
                        "phase": str(step.phase or ""),
                        "action_kind": "step",
                        "action_id": str(step.id or step.run or "step")[:240],
                        "outcome": store.OUTCOME_SUCCESS if step.ok else store.OUTCOME_FAILURE,
                        "success": step.ok,
                        "detected": bool(step.detection and str(step.detection).lower() not in ("none", "unknown", "")),
                        "detection_source": str(step.detection or "")[:80],
                        "wall_seconds": max(0.0, float(step.duration_ms or 0.0) / 1000.0),
                        "commands": 1,
                        "steps": 1,
                        "evidence_digest": str(step.id or "")[:80],
                        "metadata": {"gym_id": str(gym_id), "epoch": epoch, "status": step.status},
                    }
                )
            store.record_attempt(
                {
                    "task_id": f"{gym_id}:epoch{epoch}",
                    "scenario_key": fp["scenario_key"],
                    "gym_id": str(gym_id),
                    "scenario": str(definition.get("scenario", "")),
                    "edr_profile": fp.get("edr_profile", ""),
                    "phase": "chain",
                    "action_kind": "chain",
                    "action_id": str(chain_name or "chain")[:240],
                    "outcome": store.OUTCOME_SUCCESS if success else store.OUTCOME_FAILURE,
                    "success": success,
                    "detected": any(
                        bool(step.detection and str(step.detection).lower() not in ("none", "unknown", ""))
                        for step in result.steps
                    ),
                    "commands": len(result.steps),
                    "steps": len(result.steps),
                    "wall_seconds": max(0.0, (result.finished_at - result.started_at) if result.finished_at else 0.0),
                    "evidence_digest": str(result.run_id or f"{gym_id}:{epoch}")[:80],
                    "metadata": {
                        "gym_id": str(gym_id),
                        "epoch": epoch,
                        "ok": success,
                        "verdict": verdict,
                        "evidence_verified": bool(finalization.get("evidence_verified", False)),
                    },
                }
            )
        except Exception:
            pass
        outputs = "\n".join(step.output for step in result.steps if step.output)
        captured_steps = sum(1 for step in result.steps if step.ok and step.captured)
        if dry_run:
            status = "dry-run"
        elif success:
            status = "done"
        else:
            status = "partial" if verdict == "partial" else "failed"
        return {
            "_direct": True,
            "status": status,
            "verdict": verdict,
            "success": success,
            "findings": captured_steps,
            "wall_seconds": max(0.0, (result.finished_at - result.started_at) if result.finished_at else 0.0),
            "commands": len(result.steps),
            "commands_ok": sum(1 for step in result.steps if step.ok),
            "commands_failed": sum(1 for step in result.steps if not step.ok),
            "steps": [step.to_dict() for step in result.steps],
            "phase_verdicts": phase_verdicts,
            "finalization": finalization,
            "output": outputs[:MAX_OUTPUT_CHARS],
        }

    def _run_loop(epoch: int) -> dict[str, Any]:
        from modules.lazy_runner import LoopRunConfig, run_loop

        goal = str(definition.get("objective") or definition.get("description") or definition.get("name") or gym_id)
        config = LoopRunConfig(
            goal=goal,
            target=target,
            rounds=max(1, int(rounds or 4)),
            workers=1,
            dry_run=dry_run,
            lab=str(gym_id),
        )
        result = run_loop(shell, getattr(shell, "params", {}) if shell is not None else {}, config)
        task_id = str(result.get("task_id", "") or config.task_id or "")
        verdict_block = result.get("verdict") if isinstance(result.get("verdict"), Mapping) else {}
        return {
            "task_id": task_id,
            "status": str(result.get("status", "") or ""),
            "verdict": str(verdict_block.get("verdict", "") or ""),
            "success": bool(result.get("success", False) or result.get("status") in ("done", "pentest_proven")),
        }

    execute = (lambda epoch: _run_chain(epoch)) if chain is not None else _run_loop
    return run_epochs(
        gym_id,
        count,
        execute,
        target=target,
        definition=definition,
        context=base_context,
        report_dir=report_dir,
    )


__all__ = [
    "AUTO_EPOCHS_FILENAME",
    "EPOCHS_DIR",
    "MAX_EPOCHS",
    "EpochRecord",
    "metrics_from_task",
    "recent_reports",
    "record_auto_epoch",
    "render_summary",
    "run_epochs",
    "run_gym_epochs",
    "summarize",
]
