"""VoidBox behavioural-analysis gym — third Red Team Gym scenario.

VoidBox (https://github.com/ParityLock/VoidBox) is an Any.Run-inspired,
Ring-3 dynamic malware analysis sandbox for Windows Sandbox. LazyOwn does
not drive it over a network API: the Windows host runs VoidBox headless
and drops its exports (``report.json``, ``events.jsonl``,
``behavior_graph.html``, ``capture_lite.pcap``) into the shared export
directory. This module is the single control plane for that exchange:

- resolve the export directory from ``orchestrator.environment`` (the
  same alternate-disk contract the AD lab uses, so heavy artefacts live
  on another disk);
- ingest one export into ``sessions/ctf/voidbox_<run>/record.json``
  records keyed by the gym playbook vectors;
- expose ``catalogue``/``get``/``scoreboard`` for the gym surfaces
  (signalman, lazybox, ``gym submit``).

The sandbox itself runs on a Windows host — on a Linux-only checkout the
module stays read-only and reports ``not_ready`` instead of failing.

Example:
    >>> from modules.voidbox_gym import status
    >>> status()  # doctest: +SKIP
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger("voidbox_gym")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXPORT_DIR = REPO_ROOT / "sessions" / "voidbox"
INDEX_PATH = REPO_ROOT / "playbooks" / "gym_voidbox.yaml"
MALICIOUS_VERDICTS = frozenset({"malicious", "suspicious"})


def export_dir() -> Path:
    """Resolve the VoidBox export directory.

    Precedence: explicit process env ``GYM_INSTALL_PATH``, then
    ``orchestrator.environment.GYM_INSTALL_PATH`` (alternate-disk
    contract), then the sessions fallback.

    Args:
        None.

    Returns:
        Existing-or-creatable export directory path.
    """
    import os

    from modules.orchestrator_config import applied_environment

    candidate = str(os.environ.get("GYM_INSTALL_PATH", "") or "").strip()
    if not candidate:
        try:
            applied = applied_environment()
            candidate = str(applied.get("GYM_INSTALL_PATH", "") or "").strip() if isinstance(applied, dict) else ""
        except Exception:
            candidate = ""
    path = Path(candidate) if candidate else DEFAULT_EXPORT_DIR
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return DEFAULT_EXPORT_DIR
    return path


def _load_json(path: Path) -> dict[str, Any]:
    """Load one JSON document, empty dict on any failure."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _load_doc(path: Path) -> dict[str, Any]:
    """Load one YAML/JSON document, empty dict on any failure."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        import yaml

        parsed = yaml.safe_load(text)
        return parsed if isinstance(parsed, dict) else {}
    except ImportError:
        return _load_json(path)
    except Exception:
        return _load_json(path)


def _load_events(path: Path) -> list[dict[str, Any]]:
    """Load one JSONL event stream, empty list on any failure."""
    events: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
    except OSError:
        return []
    return events


def _heuristic_mitre_ids(report: dict[str, Any]) -> list[str]:
    """Collect MITRE ids from the VoidBox heuristic hits."""
    ids: list[str] = []
    for hit in report.get("heuristic_hits", []) or []:
        if isinstance(hit, dict):
            mitre = str(hit.get("mitre_id", "") or "").strip()
            if mitre and mitre not in ids:
                ids.append(mitre)
    return ids


def status() -> dict[str, Any]:
    """Return one status snapshot for the LazyBox gym dashboard.

    Args:
        None.

    Returns:
        Row dict with ``ready`` (exports present), ``runs`` (count of
        ingested-able export directories) and ``kind`` ``external``.
    """
    root = export_dir()
    runs = sorted(
        (p for p in root.glob("*") if p.is_dir() and (p / "report.json").is_file()),
        key=lambda p: p.name,
    )
    return {
        "scenario": "voidbox",
        "description": "VoidBox behavioural sandbox — Windows host drops report.json exports here",
        "difficulty": "medium",
        "running": bool(runs),
        "container": "",
        "ip": "",
        "ports": {},
        "node_id": "gym:voidbox",
        "kind": "external",
        "ready": bool(runs),
        "runs": [p.name for p in runs],
        "export_dir": str(root),
    }


def catalogue() -> list[dict[str, Any]]:
    """Return one catalogue row per available VoidBox export.

    Args:
        None.

    Returns:
        Rows for the signalman/lazybox surfaces.
    """
    root = export_dir()
    rows: list[dict[str, Any]] = []
    for run_dir in sorted((p for p in root.glob("*") if p.is_dir()), key=lambda p: p.name):
        report = _load_json(run_dir / "report.json")
        if not report:
            continue
        verdict = str(report.get("final_verdict", "") or "").lower()
        rows.append(
            {
                "name": run_dir.name,
                "verdict": verdict or "unknown",
                "score": int(report.get("final_score", 0) or 0),
                "mitre_hits": len(_heuristic_mitre_ids(report)),
                "events": len(_load_events(run_dir / "events.jsonl")),
                "export_dir": str(run_dir),
            }
        )
    return rows


def vulnerabilities() -> list[dict[str, Any]]:
    """Return every playbook vector of the VoidBox gym.

    Args:
        None.

    Returns:
        The vector dicts from the index playbook.
    """
    index = _load_doc(INDEX_PATH)
    vectors = [entry for entry in (index.get("vulnerabilities", []) or []) if isinstance(entry, dict)]
    return vectors


def get(vuln_id: str) -> dict[str, Any] | None:
    """Return one playbook vector entry by id.

    Args:
        vuln_id: Gym vulnerability id from the VoidBox index.

    Returns:
        The entry dict or None when unknown.
    """
    index = _load_doc(INDEX_PATH)
    for entry in index.get("vulnerabilities", []) or []:
        if isinstance(entry, dict) and str(entry.get("id", "")) == str(vuln_id):
            return entry
    return None


def _utcnow_iso() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def _evidence_text(run_dir: Path, report: dict[str, Any]) -> str:
    """Render the evidence blob checkers match against."""
    parts = [
        f"final_verdict={str(report.get('final_verdict', '') or '').lower()}",
        f"final_score={report.get('final_score', 0)}",
        f"verdict_reason={report.get('verdict_reason', '')}",
    ]
    for mitre in _heuristic_mitre_ids(report):
        parts.append(f"mitre={mitre}")
    for proc in report.get("processes", []) or []:
        if isinstance(proc, dict):
            parts.append(f"process={proc.get('name', '')}")
    for conn in report.get("connections", []) or []:
        if isinstance(conn, dict):
            parts.append(f"connection={conn.get('remote', '')}")
    for query in report.get("dns_queries", []) or []:
        parts.append(f"dns={query}")
    for event in _load_events(run_dir / "events.jsonl")[:400]:
        parts.append(f"event={event.get('type', '')}:{event.get('detail', '')}")
    return "\n".join(str(part) for part in parts)


def ingest(run_id: str, sessions_dir: str | Path | None = None) -> dict[str, Any]:
    """Ingest one VoidBox export into gym CTF records.

    Each playbook vector declares ``evidence_keys``; a vector is captured
    when any declared key appears in the rendered evidence blob. Records
    land at ``sessions/ctf/voidbox_<run>/record.json`` through the shared
    atomic ``ctf_capture.store_record`` so ``gym submit`` and the
    scoreboard see them like every other scenario.

    Args:
        run_id: Export directory name under the shared export root.
        sessions_dir: Optional sessions directory override (tests).

    Returns:
        ``{"run": run_id, "verdict": str, "score": int, "records": [...],
        "captured": int}``.

    Raises:
        FileNotFoundError: When the export or its report.json is missing.
    """
    from modules.ctf_capture import store_record
    from modules.outcome_bus import record_event

    root = export_dir()
    run_dir = root / run_id
    report_path = run_dir / "report.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"VoidBox export not found: {report_path}")
    report = _load_json(report_path)
    verdict = str(report.get("final_verdict", "") or "").lower()
    evidence = _evidence_text(run_dir, report)
    index = _load_doc(INDEX_PATH)
    records: list[dict[str, Any]] = []
    for entry in index.get("vulnerabilities", []) or []:
        if not isinstance(entry, dict):
            continue
        vuln_id = str(entry.get("id", "") or "")
        keys = [str(k) for k in (entry.get("evidence_keys", []) or [])]
        matched = [key for key in keys if key in evidence]
        record = {
            "vuln_id": vuln_id,
            "cve": str(entry.get("cve") or ""),
            "name": str(entry.get("name") or ""),
            "target": "sandbox",
            "mitre": str(entry.get("mitre") or ""),
            "service": str(entry.get("service") or ""),
            "port": str(entry.get("port") or ""),
            "severity": str(entry.get("severity") or "medium"),
            "status": "captured" if matched else "failed",
            "captured_at": _utcnow_iso(),
            "expected_checkers": keys,
            "matched_checkers": matched,
            "checks": [{"name": key, "matched": key in evidence, "bound": True, "evidence": key} for key in keys],
        }
        store_record(record, sessions_dir=sessions_dir)
        records.append(record)
        if record["status"] == "captured":
            try:
                record_event(
                    kind="ctf_capture",
                    target="sandbox",
                    metadata={
                        "vuln_id": vuln_id,
                        "severity": record.get("severity"),
                        "artifacts": [f"ctf/{vuln_id}/record.json"],
                    },
                )
            except Exception:
                pass
    captured = sum(1 for record in records if record.get("status") == "captured")
    log.info("voidbox ingest %s: verdict=%s captured=%d/%d", run_id, verdict or "unknown", captured, len(records))
    return {
        "run": run_id,
        "verdict": verdict or "unknown",
        "score": int(report.get("final_score", 0) or 0),
        "records": records,
        "captured": captured,
    }


def scoreboard(sessions_dir: str | Path | None = None) -> dict[str, Any]:
    """Aggregate the ingested VoidBox records into one scoreboard.

    Args:
        sessions_dir: Optional sessions directory override (tests).

    Returns:
        ``{"scenario": "voidbox", "runs": [...], "captured": int,
        "total": int}``.
    """
    base = Path(sessions_dir) if sessions_dir else Path("sessions")
    ctf_root = base / "ctf"
    runs: list[dict[str, Any]] = []
    captured = 0
    total = 0
    for record_dir in sorted((p for p in ctf_root.glob("voidbox_*") if p.is_dir()), key=lambda p: p.name):
        record_path = record_dir / "record.json"
        record = _load_json(record_path) if record_path.is_file() else {}
        status = str(record.get("status", "") or "")
        total += 1
        if status == "captured":
            captured += 1
        runs.append({"vuln_id": record.get("vuln_id", record_dir.name), "status": status or "missing"})
    return {"scenario": "voidbox", "runs": runs, "captured": captured, "total": total}


__all__ = [
    "DEFAULT_EXPORT_DIR",
    "catalogue",
    "export_dir",
    "get",
    "ingest",
    "scoreboard",
    "status",
    "vulnerabilities",
]
