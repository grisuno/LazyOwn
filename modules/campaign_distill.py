"""Distil one loop campaign into operator-owned YAML overlays.

One trace becomes four artefacts, all written outside the repository:

- an ``apt_chain`` YAML via :mod:`modules.chain_distill`;
- an APT playbook that groups the observed steps by kill-chain phase and
  points each phase at the distilled chain;
- a lazyaddon wrapper that exposes the chain as one trigger-only verb;
- a verb-manifest fragment for observed verbs that have no manifest yet.

Every artefact is validated with the same parser its consumer uses, and a
failed validation is reported instead of written.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from modules.chain_distill import distill, locate_traces
from modules.verb_manifest import manifest_for, parse_manifest

MAX_TRAFFIC_ROWS = 500
_ADDON_CATEGORY = "14. Yaml Addon."
_DEFAULT_COST_TOKENS = 100
_DEFAULT_COST_SECONDS = 60
_DEFAULT_COST_TOOLCALLS = 1
_DEFAULT_NOISE_WEIGHT = 0.3
_PLAYBOOK_PLATFORMS = ("linux", "windows", "any")


_TECHNIQUE_PHASE: dict[str, str] = {
    "T1003": "credential",
    "T1021": "lateral",
    "T1059": "exploit",
    "T1071": "c2",
    "T1078": "intrusion",
    "T1548": "privesc",
    "T1558": "credential",
    "T1562": "evasion",
    "T1610": "lateral",
    "T1611": "privesc",
    "T1649": "credential",
}
MAX_REFERENCE_EVENTS = 20000


def _phase_for(technique: str) -> str:
    base = str(technique or "").split(".")[0]
    return _TECHNIQUE_PHASE.get(base, "other")


@dataclass
class ReferenceBundle:
    """Outcome of distilling a telemetry-only reference campaign.

    Attributes:
        name: Campaign name.
        playbook_path: Written hunt/emulation playbook.
        addon_path: Written lazyaddon wrapper.
        sequence_path: Ordered technique sequence.
        techniques: Unique techniques observed.
        errors: Validation or write errors.
    """

    name: str
    playbook_path: str = ""
    addon_path: str = ""
    sequence_path: str = ""
    techniques: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view."""
        return {
            "name": self.name,
            "playbook_path": self.playbook_path,
            "addon_path": self.addon_path,
            "sequence_path": self.sequence_path,
            "techniques": list(self.techniques),
            "errors": list(self.errors),
        }


@dataclass
class DistillBundle:
    """Outcome of one campaign distillation.

    Attributes:
        task: Source task id.
        chain: Distilled chain name.
        chain_path: Written chain file, empty on failure.
        playbook_path: Written playbook file.
        addon_path: Written lazyaddon file.
        manifest_path: Written verb-manifest fragment.
        verbs: Observed verbs.
        errors: Validation or write errors.
    """

    task: str
    chain: str = ""
    chain_path: str = ""
    playbook_path: str = ""
    addon_path: str = ""
    manifest_path: str = ""
    verbs: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view."""
        return {
            "task": self.task,
            "chain": self.chain,
            "chain_path": self.chain_path,
            "playbook_path": self.playbook_path,
            "addon_path": self.addon_path,
            "manifest_path": self.manifest_path,
            "verbs": list(self.verbs),
            "errors": list(self.errors),
        }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        handle = path.open("r", encoding="utf-8", errors="ignore")
    except OSError:
        return rows
    with handle:
        for line in handle:
            if len(rows) >= MAX_TRAFFIC_ROWS:
                break
            text = line.strip()
            if not text:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                rows.append(data)
    return rows


def _dump_yaml(path: Path, data: dict[str, Any]) -> None:
    import yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _observed(rows: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Return ordered ``(command, verb, phase)`` triples without duplicates."""
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for row in rows:
        command = str(row.get("command", "") or "").strip()
        if not command:
            continue
        verb = command.split()[0].lower()
        key = f"{verb}:{command}"
        if key in seen:
            continue
        seen.add(key)
        manifest = manifest_for(verb)
        phase = str(getattr(manifest, "phase", "") or "other") if manifest else "other"
        out.append((command, verb, phase))
    return out


def _verb_technique(verb: str) -> str:
    """Return the first MITRE technique bound to a verb manifest, or ``""``."""
    manifest = manifest_for(verb)
    mitre = list(getattr(manifest, "mitre", ()) or ()) if manifest else []
    return mitre[0] if mitre else ""


def _build_playbook(task: str, chain_name: str, steps: list[tuple[str, str, str]]) -> dict[str, Any]:
    grouped: OrderedDict[str, list[tuple[str, str, str]]] = OrderedDict()
    for step in steps:
        grouped.setdefault(step[2], []).append(step)
    phases: list[dict[str, Any]] = []
    for phase, rows in grouped.items():
        techniques = [tech for tech in (_verb_technique(verb) for _c, verb, _p in rows) if tech]
        phases.append(
            {
                "name": phase,
                "technique_id": techniques[0] if techniques else "",
                "technique_name": "",
                "description": f"{len(rows)} recorded step(s) in {phase}.",
                "steps": [
                    {
                        "kind": "chain",
                        "run": chain_name,
                        "name": f"{verb} step",
                        "technique_id": _verb_technique(verb),
                    }
                    for _command, verb, _phase in rows
                ],
            }
        )
    return {
        "apt_name": f"ref_{task}",
        "description": "Operator playbook distilled from a local reference campaign.",
        "platforms": list(_PLAYBOOK_PLATFORMS),
        "phases": phases,
    }


def _build_addon(task: str, chain_name: str) -> dict[str, Any]:
    return {
        "name": f"ref_chain_{task}",
        "description": f"Reference chain {chain_name} distilled from task {task}.",
        "author": "local",
        "version": "1.0.0",
        "enabled": False,
        "os": "any",
        "trigger": [],
        "tool": {
            "name": f"Reference chain {task}",
            "lazycommand": f"apt_chain {chain_name}",
        },
        "category": _ADDON_CATEGORY,
    }


def _build_manifest(steps: list[tuple[str, str, str]]) -> dict[str, Any]:
    manifests: dict[str, Any] = {}
    for _command, verb, phase in steps:
        if verb in manifests or manifest_for(verb) is not None:
            continue
        entry = {
            "version": 1,
            "title": f"{verb} observed step",
            "phase": phase,
            "description": f"{verb} executed in a reference campaign; cost and noise are unmeasured.",
            "mitre": [],
            "keywords": [verb],
            "needs_target": True,
            "cost": {
                "tokens": _DEFAULT_COST_TOKENS,
                "seconds": _DEFAULT_COST_SECONDS,
                "toolcalls": _DEFAULT_COST_TOOLCALLS,
            },
            "noise": {"weight": _DEFAULT_NOISE_WEIGHT, "why": "observed once; empirical noise unknown."},
            "idempotent": False,
        }
        parse_manifest(verb, entry)
        manifests[verb] = entry
    return {"version": 1, "manifests": manifests}


def distill_reference(root: Path | str, name: str = "reference") -> ReferenceBundle:
    """Distil a telemetry-only reference campaign into a hunt playbook.

    v1.0-style evidence has alerts but no agent transcript, so no attack
    chain can be reconstructed. What it does support is an ordered
    technique sequence and a validated playbook whose phases list the
    Atomic tests for each observed technique, plus an addon wrapping the
    playbook. Everything is written under the local corpus root.

    Args:
        root: Corpus root.
        name: Campaign name used in file and playbook names.

    Returns:
        The bundle with written paths and validation errors.
    """
    from modules.reference_corpus import read_events

    base = Path(root)
    bundle = ReferenceBundle(name=name)
    rows: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for event in read_events(base):
        if not event.technique:
            continue
        rows.append(
            {
                "ts": event.ts,
                "technique": event.technique,
                "rule": event.source_rule,
                "host_id": event.host_id,
                "sensor_class": event.sensor_class,
                "confidence": event.confidence,
            }
        )
        counts[event.technique] = counts.get(event.technique, 0) + 1
        if len(rows) >= MAX_REFERENCE_EVENTS:
            break
    if not rows:
        bundle.errors.append("no technique-labelled events")
        return bundle
    rows.sort(key=lambda item: item["ts"])
    bundle.techniques = list(counts)
    out = base / "derived" / "campaigns" / name
    try:
        _dump_yaml(
            out / "sequences" / f"{name}_techniques.yaml",
            {"name": name, "schema": "reference-sequence/v1", "steps": rows},
        )
        bundle.sequence_path = str(out / "sequences" / f"{name}_techniques.yaml")
    except Exception as exc:
        bundle.errors.append(f"sequence: {exc}")
    phases: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for technique, count in counts.items():
        phase = _phase_for(technique)
        phases.setdefault(phase, []).append(
            {
                "atomic_id": technique,
                "name": f"Observed in reference telemetry ({count} alert(s))",
                "manual": True,
            }
        )
    playbook = {
        "apt_name": f"ref_hunt_{name}",
        "description": "Hunt/emulation plan distilled from local reference telemetry.",
        "platforms": list(_PLAYBOOK_PLATFORMS),
        "phases": [
            {
                "name": phase,
                "technique_id": tests[0]["atomic_id"],
                "technique_name": "",
                "description": f"Techniques observed in {phase}.",
                "atomic_tests": tests,
            }
            for phase, tests in phases.items()
        ],
    }
    try:
        from modules.apt_playbooks import AptPlaybook

        AptPlaybook.from_dict(playbook)
        path = out / "playbooks" / f"apt_ref_hunt_{name}.yaml"
        _dump_yaml(path, playbook)
        bundle.playbook_path = str(path)
    except Exception as exc:
        bundle.errors.append(f"playbook: {exc}")
    try:
        addon = {
            "name": f"ref_hunt_{name}",
            "description": f"Hunt playbook distilled from reference telemetry ({name}).",
            "author": "local",
            "version": "1.0.0",
            "enabled": False,
            "os": "any",
            "trigger": [],
            "tool": {
                "name": f"Reference hunt {name}",
                "lazycommand": f"apt_playbook run ref_hunt_{name}",
            },
            "category": _ADDON_CATEGORY,
        }
        path = out / "lazyaddons" / f"ref_hunt_{name}.yaml"
        _dump_yaml(path, addon)
        bundle.addon_path = str(path)
    except Exception as exc:
        bundle.errors.append(f"addon: {exc}")
    return bundle


def distill_campaign(
    task: str,
    output_root: Path | str,
    sessions_dir: Path | str | None = None,
) -> DistillBundle:
    """Distil one loop task into chain, playbook, addon and manifest overlays.

    Args:
        task: Loop task id.
        output_root: Local directory that receives the overlay tree.
        sessions_dir: Sessions root override.

    Returns:
        The bundle with written paths and any validation errors.
    """
    out = Path(output_root)
    bundle = DistillBundle(task=task)
    report = distill(task, sessions_dir=sessions_dir, write=True, chains_dir=out / "chains")
    bundle.chain = report.chain_name
    bundle.chain_path = report.path or ""
    bundle.errors.extend(report.errors)
    if not report.path:
        return bundle
    _exp, traffic = locate_traces(task, sessions_dir)
    rows = _read_jsonl(Path(traffic)) if traffic else []
    steps = _observed(rows)
    bundle.verbs = sorted({verb for _command, verb, _phase in steps})
    if not steps:
        bundle.errors.append("no traffic rows to group")
        return bundle
    try:
        from modules.apt_playbooks import AptPlaybook

        playbook = _build_playbook(task, report.chain_name, steps)
        AptPlaybook.from_dict(playbook)
        path = out / "playbooks" / f"apt_ref_{task}.yaml"
        _dump_yaml(path, playbook)
        bundle.playbook_path = str(path)
    except Exception as exc:
        bundle.errors.append(f"playbook: {exc}")
    try:
        addon = _build_addon(task, report.chain_name)
        path = out / "lazyaddons" / f"ref_chain_{task}.yaml"
        _dump_yaml(path, addon)
        bundle.addon_path = str(path)
    except Exception as exc:
        bundle.errors.append(f"addon: {exc}")
    try:
        manifest = _build_manifest(steps)
        path = out / "verb_manifests" / f"ref_{task}.yaml"
        _dump_yaml(path, manifest)
        bundle.manifest_path = str(path)
    except Exception as exc:
        bundle.errors.append(f"verb manifest: {exc}")
    return bundle
