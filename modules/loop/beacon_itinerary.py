"""Autonomous loop itinerary adapter for connected beacons.

Keeps ``auto_loop --beacon`` wiring out of ``modules/lazy_runner.py`` so
the hot-path module stays within its line-count ratchet while sharing the
same ``beacon_loop`` engine and scope guard.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any


def run_beacon_itinerary(
    params: dict, config: Any, *, print_msg: Any, report_result: Any, sessions_dir: str = "sessions"
) -> dict:
    """Drive one connected beacon through the complete beacon_loop itinerary.

    ``auto_loop --beacon <client_id>`` enters this branch: it uses the same
    :func:`modules.beacon_loop.run_beacon_loop` engine as the standalone
    ``beacon_loop`` verb, with strict payload scope authorization and the
    unified beaconing configuration. The returned summary is shaped like an
    orchestrator result so reports and MCP callers see one contract.

    Args:
        params: Payload mapping (scope/loop tuning).
        config: Parsed loop invocation carrying ``beacon_client_id``.

    Returns:
        Summary with ``beacon_loop`` report data and a top-level
        ``status`` of ``done`` when the itinerary reaches evidence
        success, otherwise the report verdict/aborted status.
    """
    from modules import orchestrator_config
    from modules.beacon_loop import (
        DEFAULT_GOAL,
        BeaconLoopConfig,
        run_beacon_loop,
        write_report,
    )

    safe_beacon = str(config.beacon_client_id or "").strip()
    if not safe_beacon:
        return {"task_id": config.task_id, "error": "beacon client id required", "cancelled": False}
    if config.dry_run:
        print_msg(f"[*] dry-run: beacon_loop target={safe_beacon} rounds={config.rounds}")
        return {
            "task_id": config.task_id,
            "dry_run": True,
            "beacon_client_id": safe_beacon,
            "rounds": config.rounds,
            "cancelled": False,
        }
    try:
        settings = orchestrator_config.beaconing_config()
    except Exception:
        settings = {}
    platform = str(config.beacon_platform or "").strip().lower()
    if platform not in ("linux", "windows", "macos", "darwin"):
        platform = ""
    if platform == "macos":
        platform = "linux"
    try:
        raw_interval = (params or {}).get("beacon_loop_interval_sec", 20.0)
        interval = float(raw_interval if raw_interval is not None else 20.0)
    except (TypeError, ValueError):
        interval = 20.0
    if interval < 0:
        interval = 0.0
    beacon_config = BeaconLoopConfig(
        client_id=safe_beacon,
        goal=config.goal or DEFAULT_GOAL,
        rounds=config.rounds,
        round_interval_s=interval,
        platform=platform,
        mrhyde_enabled=bool((params or {}).get("loop_mrhyde_enabled", False)),
        task_id=str(config.task_id or ""),
    )

    def _authorize(command: str) -> str:
        from core.command_scope import payload_scope_refusal

        try:
            return payload_scope_refusal(command)
        except Exception as exc:
            return f"scope check failed: {exc}"[:300]

    def _show_code(language: str, code: str, title: str) -> None:
        """Publish the beacon plan to the task activity stream and loop log."""
        try:
            from modules.code_highlight import print_syntax

            print_syntax(code, language, title)
        except Exception:
            pass
        try:
            from modules.lazy_loop import ActivityLog

            ActivityLog(config.task_id).emit(
                "beacon_loop",
                "script",
                title,
                data={"lang": language, "script": code},
            )
        except Exception:
            pass

    deadline = time.time() + config.timeout if config.timeout > 0 else None
    sessions_dir = Path((params or {}).get("sessions_dir") or sessions_dir)
    report = run_beacon_loop(
        beacon_config,
        log=print_msg,
        sessions_dir=sessions_dir,
        deadline=deadline,
        authorize=_authorize,
        code_log=_show_code,
    )
    report_path = write_report(report, sessions_dir=sessions_dir)
    verdict = str(report.verdict or "aborted")
    summary = {
        "task_id": config.task_id,
        "status": "done" if verdict == "success" else verdict,
        "verdict": verdict,
        "beacon_client_id": report.client_id,
        "goal": report.goal,
        "rounds": report.rounds_run,
        "records_seen": report.records_seen,
        "commands_queued": list(report.commands_queued),
        "evidence": list(report.evidence),
        "notes": list(report.notes),
        "report": str(report_path) if report_path else "",
        "beacon_loop_ok": verdict == "success",
        "require_full_itinerary": bool(settings.get("auto_loop_require_full_itinerary", True)),
        "cancelled": verdict == "timeout",
    }
    report_result(summary)
    return summary


__all__ = ["run_beacon_itinerary"]
