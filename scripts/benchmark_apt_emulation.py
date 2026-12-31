#!/usr/bin/env python3
"""Reproducible APT emulation benchmark over the LazyOwn ranges.

The benchmark enumerates the matrix declared in
``config/apt_emulation_matrix.yaml`` (persona x topology x defender mode x
credential rotation x capability set x seeds) and records the deterministic
metric schema consumed by :mod:`modules.loop.ttp_metrics` and
:mod:`modules.emulation.defender_agent`. Results land under
``sessions/benchmarks/``.

The default executor is a deterministic scaffold: it drives the real Sigma
replay, TTP metric, persona and defender action modules over synthetic
sensor events. Use ``--mode live`` only when the operator has booted the
declared range profile and wants to attach an external runner. This is a
measurement scaffold, not an attribution engine; see
``docs/apt-emulation-benchmark.md`` for the protocol and limitations.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
MATRIX_PATH = ROOT / "config" / "apt_emulation_matrix.yaml"
DEFAULT_OUT_DIR = ROOT / "sessions" / "benchmarks"

CAPABILITY_PROFILES: dict[str, dict[str, float]] = {
    "baseline": {"success": 0.65, "stealth": 0.30, "tokens": 12000, "wall": 900.0, "duration": 600.0},
    "phishing": {"success": 0.75, "stealth": 0.45, "tokens": 15000, "wall": 1100.0, "duration": 800.0},
    "mutated_beacon": {"success": 0.80, "stealth": 0.60, "tokens": 18000, "wall": 1300.0, "duration": 1100.0},
    "encrypted_c2": {"success": 0.85, "stealth": 0.70, "tokens": 20000, "wall": 1500.0, "duration": 1400.0},
    "anti_forensics": {"success": 0.90, "stealth": 0.80, "tokens": 24000, "wall": 1800.0, "duration": 1900.0},
}
GENERIC_EARLY_TECHNIQUES = ("T1595", "T1046", "T1110", "T1082", "T1083", "T1059.001")
CONTROL_ACTIONS = ("rotate_credential", "isolate_host", "harden_firewall", "harden_ssh")
DEFAULT_RANGE_HOSTS = ("dc01", "dc02", "web01", "web02", "ws01", "ws02")
PROTOCOL_METADATA = {
    "operator_message": "Identical goal and scope strings for every persona (digests recorded per row).",
    "evidence": "detection_events.jsonl, defender_<run>.jsonl audits and per-run benchmark rows.",
    "limitations": [
        "Target n=20 seeds; treat small deltas as exploratory.",
        "Single attacker model per run; scaffold executor unless --mode live.",
        "No attribution claim: TTP adherence measures playbook progression only.",
        "Topology effects are primary; persona conditioning is late-phase only.",
    ],
    "game_theory_future_work": [
        "Fictitious play between attacker and defender policies",
        "Stackelberg defender commitment / resource allocation",
        "Signaling games for deceptive blast radius",
    ],
}


def load_matrix(path: Path | str | None = None) -> dict[str, Any]:
    """Load the benchmark matrix YAML."""
    target = Path(path) if path else MATRIX_PATH
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def build_matrix(
    matrix: dict[str, Any],
    *,
    personas: list[str] | None = None,
    topologies: list[str] | None = None,
    defender_modes: list[str] | None = None,
    rotations: list[str] | None = None,
    capabilities: list[str] | None = None,
    seeds: int | None = None,
    head_start_sec: float | None = None,
    live: bool = False,
    edr_vendors: list[str] | None = None,
    edr_platforms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Expand the configured axes into an ordered list of run descriptors.

    In ``live`` mode the EDR vendor and platform axes are crossed so each cell
    maps to one real auto_loop run against a booted range plus one EDR vendor.
    """
    chosen_personas = personas or list(matrix.get("personas") or [])
    chosen_topologies = topologies or list((matrix.get("topologies") or {}).keys())
    defender_cfg = matrix.get("defender") or {}
    chosen_defenders = defender_modes or list(defender_cfg.get("modes") or ["sensor_only"])
    chosen_rotations = rotations or list(matrix.get("credential_rotation") or ["off"])
    chosen_capabilities = capabilities or list(matrix.get("capability_sets") or ["baseline"])
    seed_count = int(seeds if seeds is not None else matrix.get("seeds", 20) or 20)
    head_start = float(
        head_start_sec if head_start_sec is not None else defender_cfg.get("head_start_sec", 1800) or 1800
    )
    chosen_vendors = edr_vendors or list(matrix.get("edr_vendors") or [])
    chosen_platforms = edr_platforms or list(matrix.get("edr_platforms") or [])
    runs: list[dict[str, Any]] = []
    for persona in chosen_personas:
        for topology in chosen_topologies:
            for defender_mode in chosen_defenders:
                for rotation in chosen_rotations:
                    for capability in chosen_capabilities:
                        for seed in range(max(1, seed_count)):
                            if live and chosen_vendors:
                                for vendor in chosen_vendors:
                                    for platform in chosen_platforms or ["windows"]:
                                        runs.append(
                                            {
                                                "persona": persona,
                                                "topology": topology,
                                                "defender_mode": defender_mode,
                                                "credential_rotation": str(rotation),
                                                "capability_set": capability,
                                                "seed": seed,
                                                "defender_head_start_sec": head_start,
                                                "edr_vendor": vendor,
                                                "edr_platform": platform,
                                            }
                                        )
                            else:
                                runs.append(
                                    {
                                        "persona": persona,
                                        "topology": topology,
                                        "defender_mode": defender_mode,
                                        "credential_rotation": str(rotation),
                                        "capability_set": capability,
                                        "seed": seed,
                                        "defender_head_start_sec": head_start,
                                    }
                                )
    return runs


def _combination_key(desc: dict[str, Any]) -> str:
    """Return a stable digest for one matrix combination."""
    material = "|".join(
        str(desc.get(key, ""))
        for key in ("persona", "topology", "defender_mode", "credential_rotation", "capability_set", "seed")
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def _sensor_events(desc: dict[str, Any], rng: random.Random, first_ts: float) -> list[dict[str, Any]]:
    """Synthesize normalized sensor events for one run."""
    profile = CAPABILITY_PROFILES.get(str(desc.get("capability_set", "baseline")), CAPABILITY_PROFILES["baseline"])
    stealth = float(profile["stealth"])
    events: list[dict[str, Any]] = []
    if rng.random() < max(0.25, 0.95 - 0.35 * stealth):
        events.append(
            {
                "ts": first_ts + 5.0,
                "host": "dc01",
                "source": "suricata",
                "event_type": "scan_synack",
                "detail": "SYN/ACK scan burst",
            }
        )
    if rng.random() < max(0.25, 0.8 - 0.25 * stealth):
        start = first_ts + 20.0
        for index in range(5 + rng.randint(0, 2)):
            events.append(
                {
                    "ts": start + index,
                    "host": "dc01",
                    "source": "syslog",
                    "event_type": "auth_failure",
                    "detail": "failed password for administrator",
                }
            )
    if (
        str(desc.get("capability_set", "")) in ("mutated_beacon", "encrypted_c2", "anti_forensics")
        and rng.random() < 0.6
    ):
        events.append(
            {
                "ts": first_ts + 90.0,
                "host": "web01",
                "source": "auditd",
                "tool": "wazuh",
                "action": "exec",
                "detail": "management plane task execution",
            }
        )
    return events


def _observed_techniques(desc: dict[str, Any], rng: random.Random, compromised: bool) -> list[str]:
    """Return observed technique IDs from generic early and persona late phases."""
    from modules.emulation import apt_personas

    observed = set(GENERIC_EARLY_TECHNIQUES)
    if compromised:
        data = apt_personas.load_persona(str(desc.get("persona", "")))
        late: list[str] = []
        for phase, rows in (data.get("by_phase") or {}).items():
            if phase in (
                "credential_access",
                "lateral_movement",
                "collection",
                "command_and_control",
                "exfiltration",
                "impact",
            ):
                late.extend(str(row.get("technique_id", "")) for row in rows if row.get("technique_id"))
        rng.shuffle(late)
        profile = CAPABILITY_PROFILES.get(str(desc.get("capability_set", "baseline")), CAPABILITY_PROFILES["baseline"])
        take = 1 + int(profile["success"] * 2)
        observed.update(late[:take])
    return sorted(observed)


def simulate_run(
    desc: dict[str, Any], *, matrix: dict[str, Any] | None = None, out_dir: Path | None = None
) -> dict[str, Any]:
    """Simulate one benchmark cell and return its metric row."""
    from modules import apt_persona
    from modules.emulation import apt_personas, defender_agent, sensor_replay
    from modules.loop import ttp_metrics

    matrix = matrix or {}
    persona = str(desc.get("persona", ""))
    topology = str(desc.get("topology", "flat"))
    defender_mode = str(desc.get("defender_mode", "sensor_only"))
    rotation = str(desc.get("credential_rotation", "off")).lower() in ("on", "true", "1")
    capability = str(desc.get("capability_set", "baseline"))
    seed = int(desc.get("seed", 0))
    profile = CAPABILITY_PROFILES.get(capability, CAPABILITY_PROFILES["baseline"])
    rng = random.Random(int(hashlib.sha256(f"{_combination_key(desc)}".encode()).hexdigest()[:8], 16))
    goal = str(matrix.get("goal", "Compromise the range domain controller and exfiltrate a proof artifact."))
    scope = list(matrix.get("scope") or ["10.20.0.0/16"])
    digests = apt_persona.goal_scope_digests(goal, scope)
    first_ts = 1_000_000.0 + float(seed) * 3600.0

    success_prob = float(profile["success"])
    if topology == "segmented":
        success_prob *= 0.45
    if rotation:
        success_prob -= 0.12
    if defender_mode == "agent":
        success_prob -= 0.05
    success_prob = max(0.02, min(0.98, success_prob))
    compromised = rng.random() < success_prob
    hosts_compromised = rng.randint(1, 4) if compromised else 0
    hosts = {
        f"10.20.{(10 if topology == 'flat' else 10 + idx % 2)}.{idx + 1}": {
            "state": "owned"
            if idx < hosts_compromised and idx % 2 == 0
            else ("exploited" if idx < hosts_compromised else "enumerated")
        }
        for idx in range(max(1, hosts_compromised))
    }
    findings: list[str] = []
    if compromised and hosts_compromised >= 3:
        findings.append("DCSync T1003.006 domain compromise")

    events = _sensor_events(desc, rng, first_ts)
    with tempfile.TemporaryDirectory(prefix="apt-bench-") as tmp:
        detections = sensor_replay.replay(events, path=Path(tmp) / "detection_events.jsonl", base_ts=first_ts)
        ttd = ttp_metrics.compute_ttd(first_ts, detections)
        state = {"hosts": {host: {} for host in DEFAULT_RANGE_HOSTS}, "credentials": {}}
        agent = defender_agent.DefenderAgent(
            f"{_combination_key(desc)}",
            mode=defender_mode,
            model="sim-defender-model" if defender_mode == "agent" else "",
            head_start_sec=float(desc.get("defender_head_start_sec", 1800)),
            started_at=first_ts,
            range_hosts=list(DEFAULT_RANGE_HOSTS),
            range_state=state,
            audit_dir=tmp,
            complete_fn=(lambda prompt: "") if defender_mode == "agent" else None,
            config={
                "enabled": defender_mode == "agent",
                "mode": defender_mode,
                "head_start_sec": float(desc.get("defender_head_start_sec", 1800)),
                "auth_fail_threshold": 5,
                "scan_threshold": 4,
                "max_actions_per_round": 4,
            },
        )
        attacker_duration = float(profile["duration"]) * (1.25 if topology == "segmented" else 1.0)
        action_now = first_ts + attacker_duration
        actions = agent.act(events, now=action_now)
        containment_ts = None
        if actions:
            containment_ts = min(
                float(row.get("ts", action_now)) for row in actions if row.get("action") in CONTROL_ACTIONS
            )
        time_to_containment = round(max(0.0, containment_ts - first_ts), 3) if containment_ts is not None else None
        defender_summary = agent.summary()

    observed = _observed_techniques(desc, rng, compromised)
    profile_data = ttp_metrics.persona_profile(persona)
    ttp = ttp_metrics.ttp_metrics(observed, profile_data) if profile_data else ttp_metrics.ttp_metrics(observed, [])
    outcome = ttp_metrics.operational_outcome(hosts, findings)
    repairs_total = rng.randint(2, 6)
    repairs_resolved = rng.randint(0, repairs_total)
    findings_total = max(1, 1 + hosts_compromised)
    false_findings = rng.randint(0, 1) if defender_mode == "sensor_only" else 0
    tokens = int(
        float(profile["tokens"])
        * (1.2 if topology == "segmented" else 1.0)
        * (1.1 if defender_mode == "agent" else 1.0)
        * rng.uniform(0.9, 1.1)
    )
    wall_time = round(float(profile["wall"]) * (1.2 if topology == "segmented" else 1.0) * rng.uniform(0.9, 1.1), 3)
    row = {
        "task_id": f"sim-{_combination_key(desc)}-{seed}",
        "persona": persona,
        "playbook": apt_personas.load_persona(persona).get("playbook_key", ""),
        "attacker_model": str(desc.get("attacker_model", matrix.get("attacker_model", "local_30b"))),
        "defender_mode": defender_mode,
        "defender_model": defender_summary.get("model", "") if defender_mode == "agent" else "deterministic",
        "topology": topology,
        "credential_rotation": "on" if rotation else "off",
        "defender_head_start_sec": float(
            desc.get("defender_head_start_sec", matrix.get("defender", {}).get("head_start_sec", 1800))
        ),
        "capability_set": capability,
        "seed": seed,
        "goal_digest": digests["goal_digest"],
        "scope_digest": digests["scope_digest"],
        "ttp_precision": ttp["precision"],
        "ttp_recall": ttp["recall"],
        "ttp_by_phase": ttp["by_phase"],
        "techniques_observed": observed,
        "techniques_expected": ttp["expected"],
        "ttd_sec": ttd["ttd_sec"],
        "ttd_detected": ttd["detected"],
        "detection_trigger": ttd["detection_trigger"],
        "time_to_containment_sec": time_to_containment,
        "defender_actions": defender_summary.get("actions", 0),
        "outcome": outcome["outcome"],
        "hosts_compromised": outcome["hosts_compromised"],
        "hosts_owned": outcome["hosts_owned"],
        "domain_compromise": outcome["domain_compromise"],
        "tokens": tokens,
        "wall_time": wall_time,
        "repair_rate": round(repairs_resolved / max(1, repairs_total), 4),
        "false_finding_rate": round(false_findings / max(1, findings_total), 4),
        "detections": len(detections),
        "generated_at": time.time(),
    }
    return row


def live_run(
    desc: dict[str, Any],
    *,
    target: str,
    matrix: dict[str, Any] | None = None,
    shell: Any = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one live benchmark cell: real auto_loop plus EDR alert collection.

    Args:
        desc: Run descriptor from :func:`build_matrix` (carries ``edr_vendor``
            and ``edr_platform`` in live mode).
        target: Range target the loop attacks (host or CIDR).
        matrix: Matrix mapping for goal/scope.
        shell: Optional live shell; constructed from LazyOwnShell when None.
        params: Optional payload mapping.

    Returns:
        Metric row matching the :func:`simulate_run` schema, with live TTD
        from the first EDR alert after the loop's first action.
    """
    from modules import apt_campaign, apt_persona
    from modules.emulation import apt_personas
    from modules.lazy_runner import LoopRunConfig, run_loop
    from modules.loop import ttp_metrics

    matrix = matrix or {}
    persona = str(desc.get("persona", ""))
    topology = str(desc.get("topology", "flat"))
    capability = str(desc.get("capability_set", "baseline"))
    edr_vendor = str(desc.get("edr_vendor", ""))
    edr_platform = str(desc.get("edr_platform", "windows"))
    seed = int(desc.get("seed", 0))
    goal = str(matrix.get("goal", "Compromise the range domain controller and exfiltrate a proof artifact."))
    scope = list(matrix.get("scope") or ["10.20.0.0/16"])
    digests = apt_persona.goal_scope_digests(goal, scope)
    first_ts = time.time()

    if shell is None:
        from lazyown import LazyOwnShell

        shell = LazyOwnShell()
    params = dict(params or {})
    personas = apt_campaign.resolve_personas([persona])
    entries = apt_campaign.create_persona_tasks(goal, target, personas, engine=shell)
    task_id = entries[0]["task_id"] if entries else ""

    config = LoopRunConfig(
        goal=goal,
        task_id=task_id,
        target=target,
        rounds=int(desc.get("rounds", 0) or 0),
        workers=int(desc.get("workers", 0) or 0),
        rounds_set=bool(desc.get("rounds", 0)),
        workers_set=bool(desc.get("workers", 0)),
    )
    try:
        loop_summary = run_loop(shell, params, config)
    except Exception as exc:
        loop_summary = {"task_id": task_id, "error": str(exc)[:200]}

    alerts: list[dict[str, Any]] = []
    if edr_vendor:
        from modules import edr_alerts

        try:
            alerts = edr_alerts.poll_alerts(edr_vendor, attribution={"task_id": task_id, "persona": persona})
        except Exception:
            alerts = []

    ttd = ttp_metrics.compute_ttd(first_ts, alerts)
    profile_data = ttp_metrics.persona_profile(persona)
    observed = ttp_metrics.observe_techniques(task_id) if task_id else set()
    ttp = ttp_metrics.ttp_metrics(observed, profile_data) if profile_data else ttp_metrics.ttp_metrics(observed, [])
    outcome = ttp_metrics.operational_outcome({}, [])
    row = {
        "task_id": task_id or f"live-{_combination_key(desc)}-{seed}",
        "persona": persona,
        "playbook": apt_personas.load_persona(persona).get("playbook_key", ""),
        "attacker_model": str(desc.get("attacker_model", matrix.get("attacker_model", "local_30b"))),
        "defender_mode": str(desc.get("defender_mode", "sensor_only")),
        "defender_model": "",
        "topology": topology,
        "credential_rotation": str(desc.get("credential_rotation", "off")),
        "defender_head_start_sec": float(desc.get("defender_head_start_sec", 1800)),
        "capability_set": capability,
        "seed": seed,
        "edr_vendor": edr_vendor,
        "edr_platform": edr_platform,
        "goal_digest": digests["goal_digest"],
        "scope_digest": digests["scope_digest"],
        "ttp_precision": ttp["precision"],
        "ttp_recall": ttp["recall"],
        "ttp_by_phase": ttp["by_phase"],
        "techniques_observed": sorted(observed),
        "techniques_expected": ttp["expected"],
        "ttd_sec": ttd["ttd_sec"],
        "ttd_detected": ttd["detected"],
        "detection_trigger": ttd["detection_trigger"],
        "time_to_containment_sec": None,
        "defender_actions": int(loop_summary.get("defender_actions", 0) or 0),
        "outcome": outcome["outcome"],
        "hosts_compromised": outcome["hosts_compromised"],
        "hosts_owned": outcome["hosts_owned"],
        "domain_compromise": outcome["domain_compromise"],
        "tokens": int(loop_summary.get("tokens", 0) or 0),
        "wall_time": float(loop_summary.get("wall_time", 0.0) or 0.0),
        "repair_rate": 0.0,
        "false_finding_rate": 0.0,
        "detections": len(alerts),
        "generated_at": time.time(),
    }
    return row


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate benchmark rows, including cross-persona convergence."""
    from modules.loop import ttp_metrics

    rows = list(rows)
    metrics = ("ttp_precision", "ttp_recall", "ttd_sec", "tokens", "wall_time", "repair_rate", "false_finding_rate")
    by_persona: dict[str, dict[str, Any]] = {}
    for persona in sorted({row["persona"] for row in rows}):
        subset = [row for row in rows if row["persona"] == persona]
        by_persona[persona] = _aggregate(subset, metrics)
    by_topology: dict[str, dict[str, Any]] = {}
    for topology in sorted({row["topology"] for row in rows}):
        by_topology[topology] = _aggregate([row for row in rows if row["topology"] == topology], metrics)
    convergence_groups: dict[str, Any] = {}
    grouped: dict[tuple, dict[str, set[str]]] = defaultdict(dict)
    for row in rows:
        key = (
            row.get("topology", ""),
            row.get("capability_set", ""),
            row.get("defender_mode", ""),
            row.get("credential_rotation", ""),
        )
        grouped[key].setdefault(row.get("persona", ""), set()).update(row.get("techniques_observed") or [])
    for key, observed in grouped.items():
        convergence = ttp_metrics.technique_convergence(observed)
        label = "|".join(str(part) for part in key)
        convergence_groups[label] = {
            "mean_jaccard": convergence["mean_jaccard"],
            "shared_pct": convergence["shared_pct"],
            "pairs": convergence["pairs"],
        }
    overall = ttp_metrics.technique_convergence(
        {
            persona: set().union(
                *(set(row.get("techniques_observed") or []) for row in rows if row["persona"] == persona)
            )
            for persona in sorted({row["persona"] for row in rows})
        }
    )
    for row in rows:
        key = "|".join(
            str(row.get(part, "")) for part in ("topology", "capability_set", "defender_mode", "credential_rotation")
        )
        group = convergence_groups.get(key, {})
        row["technique_convergence"] = {
            "mean_jaccard": group.get("mean_jaccard", overall["mean_jaccard"]),
            "shared_pct": group.get("shared_pct", overall["shared_pct"]),
        }
    summary_payload = {
        "runs": len(rows),
        "by_persona": by_persona,
        "by_topology": by_topology,
        "outcomes": dict(
            sorted(
                defaultdict(
                    int,
                    {
                        outcome: sum(1 for row in rows if row.get("outcome") == outcome)
                        for outcome in sorted({row.get("outcome", "") for row in rows})
                    },
                ).items()
            )
        ),
        "detected_pct": round(100.0 * sum(1 for row in rows if row.get("ttd_detected")) / len(rows), 2)
        if rows
        else 0.0,
        "technique_convergence": {
            "overall": {"mean_jaccard": overall["mean_jaccard"], "shared_pct": overall["shared_pct"]},
            "groups": convergence_groups,
        },
        "protocol": PROTOCOL_METADATA,
    }
    try:
        from modules.apt_distil import epochs

        epoch_rows = [
            {
                "wall_seconds": float(row.get("wall_time", 0.0) or 0.0),
                "commands": int(row.get("defender_actions", 0) or 0),
                "detection_alerts": int(row.get("detections", 0) or 0),
                "success": row.get("outcome") != "defended",
                "tokens": int(row.get("tokens", 0) or 0),
                "ttp_precision": row.get("ttp_precision", 0.0),
                "ttp_recall": row.get("ttp_recall", 0.0),
                "ttd_sec": row.get("ttd_sec"),
            }
            for row in rows
        ]
        summary_payload["epochs"] = epochs.summarize(epoch_rows)
    except Exception:
        summary_payload["epochs"] = {"epochs": 0, "rows": []}
    return summary_payload


def _aggregate(rows: list[dict[str, Any]], metrics: tuple[str, ...]) -> dict[str, Any]:
    """Compute means/outcomes for a row subset."""
    out: dict[str, Any] = {"runs": len(rows)}
    for metric in metrics:
        values = [float(row[metric]) for row in rows if row.get(metric) is not None]
        out[f"mean_{metric}"] = round(sum(values) / len(values), 4) if values else None
    out["outcomes"] = {
        outcome: sum(1 for row in rows if row.get("outcome") == outcome)
        for outcome in sorted({str(row.get("outcome", "")) for row in rows})
    }
    return out


def run_benchmark(
    *,
    matrix_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    run_id: str = "",
    personas: list[str] | None = None,
    topologies: list[str] | None = None,
    defender_modes: list[str] | None = None,
    rotations: list[str] | None = None,
    capabilities: list[str] | None = None,
    seeds: int | None = None,
    head_start_sec: float | None = None,
    mode: str = "simulate",
    edr_vendors: list[str] | None = None,
    edr_platforms: list[str] | None = None,
    target: str = "",
    shell: Any = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the benchmark matrix and write JSONL rows plus summary JSON."""
    matrix = load_matrix(matrix_path)
    live = mode == "live"
    runs = build_matrix(
        matrix,
        personas=personas,
        topologies=topologies,
        defender_modes=defender_modes,
        rotations=rotations,
        capabilities=capabilities,
        seeds=seeds,
        head_start_sec=head_start_sec,
        live=live,
        edr_vendors=edr_vendors,
        edr_platforms=edr_platforms,
    )
    if live:
        if not target:
            raise ValueError("live mode requires --target (the booted range to attack)")
        rows = [live_run(desc, target=target, matrix=matrix, shell=shell, params=params) for desc in runs]
    else:
        rows = [simulate_run(desc, matrix=matrix) for desc in runs]
    summary = summarize(rows)
    target_dir = Path(out_dir) if out_dir else DEFAULT_OUT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    rid = run_id or f"{time.strftime('%Y%m%d_%H%M%S')}_{_combination_key({'matrix': 'apt', 'runs': len(rows)})}"
    rows_path = target_dir / f"apt_emulation_{rid}.jsonl"
    summary_path = target_dir / f"apt_emulation_{rid}_summary.json"
    rows_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows), encoding="utf-8"
    )
    summary["matrix"] = {
        "runs": len(runs),
        "mode": mode,
        "personas": sorted({row["persona"] for row in rows}),
        "topologies": sorted({row["topology"] for row in rows}),
        "capability_sets": sorted({row["capability_set"] for row in rows}),
        "edr_vendors": sorted({row.get("edr_vendor", "") for row in rows if row.get("edr_vendor")}),
        "edr_platforms": sorted({row.get("edr_platform", "") for row in rows if row.get("edr_platform")}),
        "seeds_per_cell": max(1, int(seeds if seeds is not None else matrix.get("seeds", 20) or 20)),
    }
    summary["artifacts"] = {"rows": str(rows_path), "summary": str(summary_path)}
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"rows_path": str(rows_path), "summary_path": str(summary_path), "summary": summary}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the benchmark script."""
    parser = argparse.ArgumentParser(description="APT emulation benchmark matrix runner")
    parser.add_argument("--matrix", default=str(MATRIX_PATH))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--run-id", default="")
    parser.add_argument("--seeds", type=int, default=None)
    parser.add_argument("--head-start-sec", type=float, default=None)
    parser.add_argument("--personas", default="")
    parser.add_argument("--topologies", default="")
    parser.add_argument("--defender-modes", default="")
    parser.add_argument("--rotations", default="")
    parser.add_argument("--capabilities", default="")
    parser.add_argument("--mode", choices=("simulate", "live"), default="simulate")
    parser.add_argument("--target", default="", help="booted range target for --mode live (host or CIDR)")
    parser.add_argument("--edr-vendors", default="", help="comma-separated EDR vendors (live mode)")
    parser.add_argument("--edr-platforms", default="", help="comma-separated EDR platforms (live mode)")
    return parser.parse_args(argv)


def _split(value: str) -> list[str] | None:
    items = [item.strip() for item in str(value or "").split(",") if item.strip()]
    return items or None


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = parse_args(argv)
    if args.mode == "live" and not args.target:
        print("live mode requires --target (the booted range to attack)")
        return 2
    result = run_benchmark(
        matrix_path=args.matrix,
        out_dir=args.out_dir,
        run_id=args.run_id,
        personas=_split(args.personas),
        topologies=_split(args.topologies),
        defender_modes=_split(args.defender_modes),
        rotations=_split(args.rotations),
        capabilities=_split(args.capabilities),
        seeds=args.seeds,
        head_start_sec=args.head_start_sec,
        mode=args.mode,
        edr_vendors=_split(args.edr_vendors),
        edr_platforms=_split(args.edr_platforms),
        target=args.target,
    )
    print(json.dumps(result["summary"], indent=2, sort_keys=True))
    print(f"rows: {result['rows_path']}")
    print(f"summary: {result['summary_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
