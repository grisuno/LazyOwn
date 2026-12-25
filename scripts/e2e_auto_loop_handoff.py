#!/usr/bin/env python3
"""Real-process end-to-end gate for the autonomous loop foothold handoff.

Runs the real headless shell (never under pytest, no monkeypatches) against a
gym/lab target, then verifies the durable handoff marker, the JSON result, the
beacon check-in/client id and a fresh ``beacon_loop`` report with
``verdict=success``. The handoff worker is detached and can finish after the
shell exits, so the gate polls the marker and report until ``--handoff-wait``.
Any missing artefact fails the gate with exit code 1.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LAZYOWN = ROOT / "lazyown.py"
DEFAULT_GOAL = "gain initial access and prove a shell with beacon handoff on target {target}"
WINBOX_GOAL = "run action: winbox exec --timeout 30 whoami"
DEFAULT_HANDOFF_WAIT = 600


def _parse_last_json(stdout: str) -> dict:
    for line in reversed([row for row in stdout.splitlines() if row.strip()]):
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def _marker_path(target: str, sessions_dir: Path) -> Path:
    from modules.lazy_handoff import _marker_path as handoff_marker

    return handoff_marker(target, sessions_dir)


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _fresh_report(sessions_dir: Path, client_id: str, since: float) -> tuple[Path, dict] | None:
    """Return the newest fresh beacon_loop report for ``client_id``."""
    if not client_id:
        return None
    matches = sorted(
        sessions_dir.glob(f"beacon_loop_{client_id}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    for path in matches:
        try:
            if path.stat().st_mtime < since - 2:
                continue
        except OSError:
            continue
        data = _read_json(path)
        if data:
            return path, data
    return None


def _default_goal(target: str) -> str:
    """Pick the low-variance goal for a running WinBox lab, else the generic one."""
    try:
        from modules import winbox_gym

        status = winbox_gym.vm_status() or {}
        if str(status.get("ip", "") or "").strip() == target:
            return WINBOX_GOAL
    except Exception:
        return DEFAULT_GOAL.format(target=target)
    return DEFAULT_GOAL.format(target=target)


def _wait_for_handoff(
    marker: Path,
    sessions_dir: Path,
    since: float,
    timeout_s: float,
) -> tuple[dict, dict, Path | None]:
    """Poll the marker and beacon_loop report until success or timeout."""
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    marker_data: dict = {}
    report_data: dict = {}
    report_path: Path | None = None
    while True:
        marker_data = _read_json(marker) if marker.is_file() else {}
        client_id = str(marker_data.get("client_id", "") or "")
        fresh = _fresh_report(sessions_dir, client_id, since)
        if fresh is not None:
            report_path, report_data = fresh
            if str(report_data.get("verdict", "")).strip().lower() == "success":
                return marker_data, report_data, report_path
        if str(marker_data.get("status", "")).strip().lower() == "failed" and time.monotonic() >= deadline:
            return marker_data, report_data, report_path
        if time.monotonic() >= deadline:
            return marker_data, report_data, report_path
        time.sleep(5.0)


def main() -> int:
    parser = argparse.ArgumentParser(description="E2E auto_loop beacon handoff gate")
    parser.add_argument("--target", required=True)
    parser.add_argument("--goal", default="")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--handoff-wait", type=int, default=DEFAULT_HANDOFF_WAIT)
    parser.add_argument("--sessions-dir", default=str(ROOT / "sessions"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    from core.config import load_payload

    payload = load_payload() or {}
    if not bool(payload.get("loop_beacon_handoff")):
        print("refusing: payload.json loop_beacon_handoff is not true", file=sys.stderr)
        return 1
    env = dict(os.environ)
    env.pop("PYTEST_CURRENT_TEST", None)
    env["LAZYOWN_AUTO_CRYPTO"] = "0"
    env.setdefault("LANG", "C")
    env.setdefault("LC_ALL", "C")
    if str(env.get("LAZYOWN_BEACON_HANDOFF", "") or "").strip() == "0":
        print("refusing: LAZYOWN_BEACON_HANDOFF=0 disables the handoff", file=sys.stderr)
        return 1
    goal = str(args.goal or "").strip() or _default_goal(args.target)
    sessions_dir = Path(args.sessions_dir)
    marker = _marker_path(args.target, sessions_dir)
    before_mtime = marker.stat().st_mtime if marker.is_file() else 0.0
    command = (
        f"auto_loop --target {args.target} --rounds {int(args.rounds)} --workers {int(args.workers)} "
        f"--timeout {int(args.timeout)} {json.dumps(goal)}"
    )
    started = time.time()
    proc = subprocess.run(
        [sys.executable, str(LAZYOWN), "--headless", "--json-output", "-c", command],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=max(60, int(args.timeout) + 180),
        env=env,
        check=False,
    )
    result = _parse_last_json(proc.stdout)
    marker_data, report_data, report_path = _wait_for_handoff(marker, sessions_dir, started, float(args.handoff_wait))
    if marker.is_file() and not marker_data:
        marker_data = _read_json(marker)
    failures: list[str] = []
    if proc.returncode != 0:
        failures.append(f"shell exit code {proc.returncode}")
    if not result.get("success"):
        failures.append(f"shell JSON result success is not true: {result.get('output', '')[-400:]}")
    if not marker.is_file():
        failures.append(f"handoff marker missing: {marker}")
    elif marker.stat().st_mtime < max(before_mtime, started - 2):
        failures.append(f"handoff marker was not refreshed by this run: {marker}")
    marker_status = str(marker_data.get("status", "") or "").strip().lower()
    if marker_status != "deployed":
        failures.append(f"handoff marker status is not deployed: {marker_data}")
    client_id = str(marker_data.get("client_id", "") or "")
    if not client_id:
        failures.append("handoff marker carries no client_id")
    if not report_path:
        failures.append("no fresh beacon_loop report was produced for this run")
    elif str(report_data.get("verdict", "")).strip().lower() != "success":
        failures.append(f"beacon_loop verdict is not success: {report_data.get('verdict')!r}")
    output = str(result.get("output", "") or proc.stdout)
    handoff_log = sessions_dir / f"beacon_handoff_{args.target.replace('.', '_')}.log"
    log_text = ""
    if handoff_log.is_file():
        try:
            log_text = handoff_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            log_text = ""
    combined = (output + "\n" + log_text).lower()
    if "beacon_loop" not in combined:
        failures.append("run output/handoff log never reached beacon_loop")
    summary = {
        "ok": not failures,
        "target": args.target,
        "goal": goal,
        "command": command,
        "returncode": proc.returncode,
        "marker": str(marker),
        "marker_present": marker.is_file(),
        "marker_status": marker_status,
        "client_id": client_id,
        "beacon_loop_report": str(report_path) if report_path else "",
        "beacon_loop_verdict": report_data.get("verdict", ""),
        "failures": failures,
    }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(("OK " if not failures else "FAIL ") + f"target={args.target} marker={marker}")
        for failure in failures:
            print(f"- {failure}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
