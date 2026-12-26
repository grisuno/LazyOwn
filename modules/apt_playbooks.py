"""APT Playbook Engine — map public APT reports to executable Atomic Red Team chains.

This module reads enriched playbooks from ``playbooks/apt_*.yaml`` and provides
execution, validation, and reporting without touching ``lazyown.py`` internals.

Playbook schema (enriched):
    apt_name: str
    aliases: list[str]
    source_urls: list[str]
    description: str
    platforms: list[str]
    phases:
      - name: str            # e.g. initial_access, persistence, privilege_escalation
        technique_id: str     # MITRE ATT&CK technique (e.g. T1566.001)
        technique_name: str
        description: str
        atomic_tests:
          - atomic_id: str    # ART auto_generated_guid
            name: str
            manual: bool      # If true, operator must paste command interactively
        caldera_abilities:    # Optional CALDERA ability IDs
          - ability_id: str
        detection_hints: list[str]
"""

from __future__ import annotations

import glob
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from core.console import print_succ, print_warn


@dataclass
class AtomicTestRef:
    atomic_id: str
    name: str = ""
    manual: bool = True


@dataclass
class CalderaAbilityRef:
    ability_id: str
    name: str = ""


ACTION_KINDS: tuple[str, ...] = (
    "atomic",
    "command",
    "lazyscript",
    "lua",
    "plugin",
    "lazyaddon",
    "chain",
    "emulation",
)


@dataclass
class PlaybookAction:
    """One executable step inside a playbook phase.

    ``kind`` selects the executor contract: ``atomic`` emulates the
    phase technique through Atomic Red Team, ``command`` runs a shell
    line, ``lazyscript`` a ``lazyscripts/`` script, ``lua``/``plugin``
    a plugin-registered verb, ``lazyaddon`` a registered addon via
    ``lazy_addon run``, ``chain`` nests another ``apt_chain`` and
    ``emulation`` runs the next planned technique through
    ``emulation_step`` (the same facade the auto_loop uses).
    """

    kind: str = "command"
    run: str = ""
    technique_id: str = ""
    name: str = ""
    timeout: int = 0
    sleep: float = 0.0
    jitter: float = 0.0
    continue_on_error: bool = False
    capture: str = ""
    when: str = ""
    sinks: list[str] = field(default_factory=list)


def _actions_from_raw(raw: Any) -> list[PlaybookAction]:
    """Parse one phase's ``steps`` declarations, skipping malformed ones."""
    actions: list[PlaybookAction] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind", "") or "").strip().lower() or "command"
        if kind not in ACTION_KINDS:
            kind = "command"
        actions.append(
            PlaybookAction(
                kind=kind,
                run=str(item.get("run", "") or ""),
                technique_id=str(item.get("technique_id", "") or ""),
                name=str(item.get("name", "") or ""),
                timeout=int(item.get("timeout", 0) or 0),
                sleep=float(item.get("sleep", 0.0) or 0.0),
                jitter=float(item.get("jitter", 0.0) or 0.0),
                continue_on_error=bool(item.get("continue_on_error", False)),
                capture=str(item.get("capture", "") or ""),
                when=str(item.get("when", "") or ""),
                sinks=[str(value) for value in (item.get("sinks") or []) if str(value).strip()],
            )
        )
    return actions


@dataclass
class PhaseStep:
    name: str
    technique_id: str
    technique_name: str = ""
    description: str = ""
    atomic_tests: list[AtomicTestRef] = field(default_factory=list)
    caldera_abilities: list[CalderaAbilityRef] = field(default_factory=list)
    detection_hints: list[str] = field(default_factory=list)
    steps: list[PlaybookAction] = field(default_factory=list)


@dataclass
class AptPlaybook:
    apt_name: str
    aliases: list[str] = field(default_factory=list)
    source_urls: list[str] = field(default_factory=list)
    description: str = ""
    platforms: list[str] = field(default_factory=list)
    phases: list[PhaseStep] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AptPlaybook:
        phases = []
        for ph in data.get("phases", []):
            atomic_tests = [AtomicTestRef(**t) for t in ph.get("atomic_tests", [])]
            caldera_abilities = [CalderaAbilityRef(**a) for a in ph.get("caldera_abilities", [])]
            phases.append(
                PhaseStep(
                    name=ph.get("name", ""),
                    technique_id=ph.get("technique_id", ""),
                    technique_name=ph.get("technique_name", ""),
                    description=ph.get("description", ""),
                    atomic_tests=atomic_tests,
                    caldera_abilities=caldera_abilities,
                    detection_hints=ph.get("detection_hints", []),
                    steps=_actions_from_raw(ph.get("steps")),
                )
            )
        return cls(
            apt_name=data["apt_name"],
            aliases=data.get("aliases", []),
            source_urls=data.get("source_urls", []),
            description=data.get("description", ""),
            platforms=data.get("platforms", []),
            phases=phases,
        )

    def to_summary(self) -> dict[str, Any]:
        return {
            "apt_name": self.apt_name,
            "aliases": self.aliases,
            "description": self.description,
            "platforms": self.platforms,
            "phases": len(self.phases),
            "atomic_tests": sum(len(p.atomic_tests) for p in self.phases),
            "caldera_abilities": sum(len(p.caldera_abilities) for p in self.phases),
            "actions": sum(len(p.steps) for p in self.phases),
        }


class AptPlaybookEngine:
    """Load, list, validate and execute APT playbooks."""

    def __init__(self, playbook_dir: str = "playbooks"):
        self.playbook_dir = playbook_dir
        self._playbooks: dict[str, AptPlaybook] = {}
        self._aliases: dict[str, str] = {}
        self._load_all()

    @staticmethod
    def _norm_key(name: str) -> str:
        """Normalize a playbook key, apt name or alias for lookup."""
        return str(name or "").strip().lower().replace(" ", "_").replace("-", "_")

    def _load_all(self) -> None:
        integrity_ok = None
        policy: dict[str, str] = {}
        try:
            from modules.external_assets import checksum_policy, integrity_ok, playbook_dirs

            directories = playbook_dirs(self.playbook_dir)
            policy = checksum_policy()
        except ImportError:
            directories = [Path(self.playbook_dir)]
        for directory in directories:
            for path in sorted(glob.glob(os.path.join(str(directory), "apt_*.yaml"))):
                if integrity_ok is not None and not integrity_ok(Path(path), policy):
                    continue
                try:
                    with open(path, "r") as f:
                        data = yaml.safe_load(f)
                    pb = AptPlaybook.from_dict(data)
                    key = self._norm_key(pb.apt_name)
                    self._playbooks.setdefault(key, pb)
                    names = [key, self._norm_key(os.path.splitext(os.path.basename(path))[0])]
                    names.extend(self._norm_key(alias) for alias in pb.aliases)
                    for alias in names:
                        if alias:
                            self._aliases.setdefault(alias, key)
                except Exception as e:
                    print_warn(f"[apt_playbook] Failed to load {path}: {e}")

    def list_playbooks(self) -> list[dict[str, Any]]:
        return [pb.to_summary() for pb in self._playbooks.values()]

    def get(self, name: str) -> AptPlaybook | None:
        """Return one playbook by key, apt name, file stem or alias."""
        key = self._norm_key(name)
        if key in self._playbooks:
            return self._playbooks[key]
        target = self._aliases.get(key)
        return self._playbooks.get(target) if target else None

    def resolve_key(self, name: str) -> str:
        """Return the canonical playbook key for a name or alias."""
        key = self._norm_key(name)
        if key in self._playbooks:
            return key
        return self._aliases.get(key, "")

    def validate(self, pb: AptPlaybook, atomic_path: str | None = None) -> dict[str, Any]:
        """Validate that all referenced atomic tests exist locally.

        Playbooks store MITRE technique IDs (``T1059.001``) or raw test
        GUIDs in ``atomic_id``. Technique IDs resolve through
        :mod:`modules.atomic_resolver`; GUIDs match against the local
        Atomic index. Unknown formats are reported missing, never crash.
        """
        try:
            from modules.atomic_resolver import get_resolver, is_guid, is_mitre_id
        except ImportError:  # MCP context: only modules/ is on sys.path
            from atomic_resolver import get_resolver, is_guid, is_mitre_id  # type: ignore[no-redef]

        missing_atomic: list[dict] = []
        found_atomic: list[dict] = []
        if atomic_path and os.path.exists(atomic_path):
            atomic_map = self._build_atomic_index(atomic_path)
        else:
            atomic_map = {}
        resolver = get_resolver()

        for phase in pb.phases:
            for test in phase.atomic_tests:
                ref = (test.atomic_id or "").strip()
                if is_guid(ref) and ref.lower() in {k.lower() for k in atomic_map}:
                    name = next(v for k, v in atomic_map.items() if k.lower() == ref.lower())
                    found_atomic.append({"phase": phase.name, "atomic_id": ref, "name": name})
                elif is_guid(ref) and getattr(resolver, "get_by_guid", lambda _g: None)(ref) is not None:
                    test = resolver.get_by_guid(ref)
                    found_atomic.append({"phase": phase.name, "atomic_id": ref, "name": getattr(test, "name", "")})
                elif is_mitre_id(ref):
                    candidates = resolver.list_for_technique(ref)
                    if candidates:
                        first = candidates[0]
                        found_atomic.append(
                            {
                                "phase": phase.name,
                                "atomic_id": ref,
                                "name": first.name,
                                "resolved_guid": first.guid,
                                "resolved_tests": len(candidates),
                            }
                        )
                    else:
                        missing_atomic.append(
                            {"phase": phase.name, "atomic_id": ref, "name": test.name, "reason": "no test indexed"}
                        )
                elif ref.lower() in {k.lower() for k in atomic_map}:
                    name = next(v for k, v in atomic_map.items() if k.lower() == ref.lower())
                    found_atomic.append({"phase": phase.name, "atomic_id": ref, "name": name})
                else:
                    missing_atomic.append(
                        {"phase": phase.name, "atomic_id": ref, "name": test.name, "reason": "unknown reference"}
                    )

        return {
            "apt_name": pb.apt_name,
            "phases": len(pb.phases),
            "atomic_tests_found": len(found_atomic),
            "atomic_tests_missing": len(missing_atomic),
            "missing": missing_atomic,
            "found": found_atomic,
        }

    def _build_atomic_index(self, atomic_yaml_path: str) -> dict[str, str]:
        index: dict[str, str] = {}
        yaml_files = glob.glob(os.path.join(atomic_yaml_path, "**", "*.yaml"), recursive=True)
        for file in yaml_files:
            try:
                with open(file, "r") as f:
                    data = yaml.safe_load(f)
                if "atomic_tests" in data:
                    for test in data["atomic_tests"]:
                        index[test["auto_generated_guid"]] = test["name"]
            except Exception:
                continue
        return index

    def generate_attack_plan(self, pb: AptPlaybook, output_path: str) -> None:
        """Generate a legacy ``attack_plan.yaml`` from an enriched APT playbook."""
        steps = []
        for phase in pb.phases:
            for test in phase.atomic_tests:
                steps.append({"atomic_id": test.atomic_id})
        plan = {
            "apt_name": pb.apt_name,
            "description": pb.description,
            "platforms": list(pb.platforms),
            "platform": pb.platforms[0] if pb.platforms else "",
            "steps": steps,
        }
        with open(output_path, "w") as f:
            yaml.dump(plan, f, default_flow_style=False)
        print_succ(f"[apt_playbook] Attack plan written to {output_path}")

    def report_json(self, pb: AptPlaybook, output_path: str) -> None:
        """Write a structured JSON report of the playbook for the operator."""
        report = {
            "apt_name": pb.apt_name,
            "aliases": pb.aliases,
            "source_urls": pb.source_urls,
            "description": pb.description,
            "platforms": pb.platforms,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "phases": [
                {
                    "name": ph.name,
                    "technique_id": ph.technique_id,
                    "technique_name": ph.technique_name,
                    "description": ph.description,
                    "atomic_tests": [
                        {"atomic_id": t.atomic_id, "name": t.name, "manual": t.manual} for t in ph.atomic_tests
                    ],
                    "caldera_abilities": [{"ability_id": a.ability_id, "name": a.name} for a in ph.caldera_abilities],
                    "detection_hints": ph.detection_hints,
                }
                for ph in pb.phases
            ],
        }
        with open(output_path, "w") as f:
            json.dump(report, f, indent=2)
        print_succ(f"[apt_playbook] Report written to {output_path}")
