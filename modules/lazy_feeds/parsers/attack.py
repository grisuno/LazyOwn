"""MITRE ATT&CK and CTID KEV-mapping parsers.

STIX bundles (Enterprise, Mobile, ICS) become technique rows with their
tactics, platforms, detection notes and mitigations; CTID mapping files
become ``CVE -> technique`` rows. Row schemas::

    {kind: "technique", id: "T1190", name, domain, tactics, platforms,
     description, detection, url, sub, mitigations: [{id, name, description}]}
    {kind: "kev_mapping", cve, technique, mapping_type, comment}
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.cve_ids import normalize_cve
from modules.lazy_feeds.parsers._common import clip, load_json, truthy

NAME = "attack"

KIND_TECHNIQUE = "technique"
KIND_KEV_MAPPING = "kev_mapping"

DOMAINS = ("enterprise", "mobile", "ics")


def _domain(url: str) -> str:
    """Return the ATT&CK domain a STIX document URL belongs to."""
    lowered = str(url or "").lower()
    for domain in DOMAINS:
        if domain in lowered:
            return domain
    return "enterprise"


def _external_id(obj: Mapping[str, Any]) -> tuple[str, str]:
    """Return ``(external_id, url)`` from a STIX object's references."""
    for ref in obj.get("external_references") or []:
        if not isinstance(ref, dict):
            continue
        source = str(ref.get("source_name", "") or "")
        if source.startswith("mitre"):
            return str(ref.get("external_id", "") or ""), str(ref.get("url", "") or "")
    return "", ""


def _parse_stix(doc: Mapping[str, Any], domain: str) -> list[dict[str, Any]]:
    """Convert one STIX bundle into technique rows."""
    objects = [obj for obj in doc.get("objects") or [] if isinstance(obj, dict)]
    stix_to_technique: dict[str, str] = {}
    mitigations: dict[str, dict[str, str]] = {}
    for obj in objects:
        if truthy(obj.get("revoked")) or truthy(obj.get("x_mitre_deprecated")):
            continue
        if obj.get("type") == "attack-pattern":
            technique_id, _url = _external_id(obj)
            if technique_id:
                stix_to_technique[str(obj.get("id", ""))] = technique_id
        elif obj.get("type") == "course-of-action":
            mitigation_id, _url = _external_id(obj)
            mitigations[str(obj.get("id", ""))] = {
                "id": mitigation_id,
                "name": str(obj.get("name", "") or ""),
                "description": clip(obj.get("description"), 2000),
            }
    rows: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for obj in objects:
        if truthy(obj.get("revoked")) or truthy(obj.get("x_mitre_deprecated")):
            continue
        if obj.get("type") != "attack-pattern":
            continue
        technique_id, url = _external_id(obj)
        if not technique_id:
            continue
        tactics = [
            str(phase.get("phase_name", ""))
            for phase in obj.get("kill_chain_phases") or []
            if isinstance(phase, dict) and phase.get("phase_name")
        ]
        platforms = [str(item) for item in obj.get("x_mitre_platforms") or [] if item]
        row = by_id.get(technique_id)
        if row is None:
            row = {
                "kind": KIND_TECHNIQUE,
                "id": technique_id,
                "name": str(obj.get("name", "") or ""),
                "domain": domain,
                "tactics": tactics,
                "platforms": platforms,
                "description": clip(obj.get("description")),
                "detection": clip(obj.get("x_mitre_detection")),
                "url": url,
                "sub": truthy(obj.get("x_mitre_is_subtechnique")),
                "mitigations": [],
            }
            by_id[technique_id] = row
            rows.append(row)
    for obj in objects:
        if obj.get("type") != "relationship" or obj.get("relationship_type") != "mitigates":
            continue
        if truthy(obj.get("revoked")):
            continue
        technique = stix_to_technique.get(str(obj.get("target_ref", "")))
        mitigation = mitigations.get(str(obj.get("source_ref", "")))
        if not technique or not mitigation:
            continue
        row = by_id.get(technique)
        if row is None:
            continue
        entry = {**mitigation, "how": clip(obj.get("description"), 1000)}
        if entry not in row["mitigations"]:
            row["mitigations"].append(entry)
    return rows


def _parse_ctid(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Convert one CTID KEV-mapping document into CVE rows."""
    rows: list[dict[str, Any]] = []
    for item in doc.get("mapping_objects") or []:
        if not isinstance(item, dict):
            continue
        cve = normalize_cve(str(item.get("capability_id", "")))
        technique = str(item.get("attack_object_id", "") or "").strip().upper()
        if not cve or not technique.startswith("T"):
            continue
        rows.append(
            {
                "kind": KIND_KEV_MAPPING,
                "cve": cve,
                "technique": technique,
                "mapping_type": str(item.get("mapping_type", "") or ""),
                "comment": clip(item.get("comments"), 1000),
            }
        )
    return rows


def parse(documents: Sequence[tuple[str, bytes]], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse ATT&CK STIX bundles and CTID mappings into rows.

    Args:
        documents: ``(url, payload)`` pairs.
        params: Feed parameters (unused).

    Returns:
        Technique rows followed by KEV-mapping rows, deduplicated.
    """
    technique_rows: list[dict[str, Any]] = []
    mapping_rows: list[dict[str, Any]] = []
    seen_mappings: set[tuple[str, str]] = set()
    for url, payload in documents:
        doc = load_json(payload)
        if not isinstance(doc, dict):
            continue
        if isinstance(doc.get("mapping_objects"), list):
            for row in _parse_ctid(doc):
                key = (row["cve"], row["technique"])
                if key not in seen_mappings:
                    seen_mappings.add(key)
                    mapping_rows.append(row)
        elif isinstance(doc.get("objects"), list):
            technique_rows.extend(_parse_stix(doc, _domain(url)))
    return technique_rows + mapping_rows


__all__ = ["DOMAINS", "KIND_KEV_MAPPING", "KIND_TECHNIQUE", "NAME", "parse"]
