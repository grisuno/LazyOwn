"""Ground cloud asset, identity and crown-jewel priors from Azure state.

The reference corpus ships infrastructure snapshots next to the logs:
virtual machines, key vaults, role assignments and network security groups.
They describe *what* the environment contained and *who* could reach it,
which the alert-only telemetry cannot. This module turns those snapshots
into a normalised, local-only inventory and a role-scored crown-jewel prior.

Nothing here touches a target and nothing ships in the repository: the
inventory is written under the operator's corpus root and every reader is
tolerant of missing or malformed files.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.atomic_store import save_json

SCHEMA_ASSETS = "reference-azure-assets/v1"
SCHEMA_ROLE_PRIORS = "reference-role-priors/v1"

ROLE_SCORES: dict[str, float] = {
    "domain_controller": 1.0,
    "certificate_authority": 0.95,
    "key_vault": 0.9,
    "kubernetes": 0.85,
    "file_server": 0.7,
    "web_server": 0.65,
    "egress_proxy": 0.5,
    "workstation": 0.4,
    "unknown": 0.2,
}

_HOST_ROLE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("dc", "domain_controller"),
    ("ca", "certificate_authority"),
    ("k8s", "kubernetes"),
    ("fs", "file_server"),
    ("web", "web_server"),
    ("egress", "egress_proxy"),
    ("ws", "workstation"),
)

AZURE_ROLE_NAMES: dict[str, str] = {
    "8e3af657-a8ff-443c-a75c-2fe8c4bcb635": "Owner",
    "b24988ac-6180-42a0-ab88-20f7382dd24c": "Contributor",
    "acdd72a7-3385-48ef-bd42-f606fba81ae7": "Reader",
    "00482a5a-887f-4fb3-b363-3b7fe8e74483": "Key Vault Administrator",
    "4633458b-17de-408a-b874-0445c86b69e6": "Key Vault Secrets User",
}

PRIVILEGED_ROLES = frozenset({"Owner", "Contributor", "Key Vault Administrator"})


def classify_host(name: str) -> str:
    """Return the asset role implied by a host name prefix.

    Args:
        name: Host name (``dc01``, ``k8s02``, ``ws05``...).

    Returns:
        One of :data:`ROLE_SCORES`, or ``unknown``.
    """
    text = str(name or "").strip().lower()
    for prefix, role in _HOST_ROLE_PREFIXES:
        if text.startswith(prefix):
            return role
    return "unknown"


def role_name_for_definition(role_definition_id: str) -> str:
    """Return the Azure built-in role name for a role definition id.

    Args:
        role_definition_id: Full ARM role definition id or bare GUID.

    Returns:
        The known role name, or the empty string when unmapped.
    """
    guid = str(role_definition_id or "").rstrip("/").rsplit("/", 1)[-1].strip().lower()
    return AZURE_ROLE_NAMES.get(guid, "")


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _resource_group(record: dict[str, Any]) -> str:
    group = str(record.get("resourceGroup", "") or "").strip()
    if group:
        return group
    parts = str(record.get("id", "") or "").split("/")
    lowered = [part.lower() for part in parts]
    if "resourcegroups" in lowered:
        index = lowered.index("resourcegroups")
        if index + 1 < len(parts):
            return parts[index + 1]
    return ""


def _collect(root: Path, filename: str, key: str) -> list[dict[str, Any]]:
    raw = Path(root) / "raw"
    rows: dict[str, dict[str, Any]] = {}
    if not raw.is_dir():
        return []
    for path in sorted(raw.rglob(filename)):
        if not path.is_file() or path.is_symlink():
            continue
        data = _load(path)
        if not isinstance(data, list):
            continue
        for row in data:
            if not isinstance(row, dict):
                continue
            identity = str(row.get(key, "") or "").strip()
            if identity and identity not in rows:
                rows[identity] = row
    return list(rows.values())


def _vm_asset(record: dict[str, Any]) -> dict[str, Any] | None:
    name = str(record.get("name", "") or "").strip()
    if not name:
        return None
    role = classify_host(name)
    identity = record.get("identity") if isinstance(record.get("identity"), dict) else {}
    return {
        "name": name,
        "role": role,
        "score": ROLE_SCORES.get(role, ROLE_SCORES["unknown"]),
        "resource_group": _resource_group(record),
        "location": str(record.get("location", "") or ""),
        "managed_identity": bool(identity),
    }


def _vault_asset(record: dict[str, Any]) -> dict[str, Any] | None:
    name = str(record.get("name", "") or "").strip()
    if not name:
        return None
    return {
        "name": name,
        "role": "key_vault",
        "score": ROLE_SCORES["key_vault"],
        "resource_group": _resource_group(record),
        "location": str(record.get("location", "") or ""),
        "managed_identity": False,
    }


def _role_assignment(record: dict[str, Any]) -> dict[str, Any] | None:
    definition = str(record.get("roleDefinitionId", "") or "")
    name = role_name_for_definition(definition) or str(record.get("roleName", "") or "")
    principal = str(record.get("principalName", "") or record.get("principalId", "") or "").strip()
    if not principal:
        return None
    return {
        "principal": principal,
        "principal_type": str(record.get("principalType", "") or ""),
        "role": name,
        "privileged": name in PRIVILEGED_ROLES,
        "scope": str(record.get("scope", "") or ""),
    }


def _network_summary(nsgs: list[dict[str, Any]]) -> dict[str, int]:
    allow_inbound = 0
    rules = 0
    for group in nsgs:
        for rule in group.get("securityRules", []) or []:
            if not isinstance(rule, dict):
                continue
            rules += 1
            if str(rule.get("direction", "")).lower() == "inbound" and str(rule.get("access", "")).lower() == "allow":
                allow_inbound += 1
    return {"security_groups": len(nsgs), "security_rules": rules, "allow_inbound": allow_inbound}


def build_inventory(
    virtual_machines: list[dict[str, Any]],
    key_vaults: list[dict[str, Any]],
    role_assignments: list[dict[str, Any]],
    security_groups: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble a normalised inventory from raw Azure state records.

    Args:
        virtual_machines: ``vms.json`` records.
        key_vaults: ``keyvaults.json`` records.
        role_assignments: ``role-assignments.json`` records.
        security_groups: ``nsgs.json`` records.

    Returns:
        ``reference-azure-assets/v1`` document.
    """
    assets: list[dict[str, Any]] = []
    for record in virtual_machines:
        asset = _vm_asset(record)
        if asset is not None:
            assets.append(asset)
    for record in key_vaults:
        asset = _vault_asset(record)
        if asset is not None:
            assets.append(asset)
    assignments = [row for row in (_role_assignment(item) for item in role_assignments) if row]
    privileged = [row for row in assignments if row["privileged"]]
    return {
        "schema": SCHEMA_ASSETS,
        "assets": sorted(assets, key=lambda row: (-float(row["score"]), row["name"])),
        "role_assignments": assignments,
        "privileged_principals": len(privileged),
        "network": _network_summary(security_groups),
    }


def ingest_azure_state(root: Path | str) -> dict[str, Any]:
    """Read Azure state snapshots under a corpus root and write the inventory.

    Args:
        root: Corpus root.

    Returns:
        The inventory; an empty document when no snapshots are present.
    """
    base = Path(root)
    inventory = build_inventory(
        _collect(base, "vms.json", "name"),
        _collect(base, "keyvaults.json", "name"),
        _collect(base, "role-assignments.json", "id"),
        _collect(base, "nsgs.json", "id"),
    )
    if not inventory["assets"] and not inventory["role_assignments"]:
        return {**inventory, "written": False}
    destination = base / "derived" / "assets" / "azure.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_json(destination, inventory)
    role_priors = {
        "schema": SCHEMA_ROLE_PRIORS,
        "hosts": {asset["name"]: {"role": asset["role"], "score": asset["score"]} for asset in inventory["assets"]},
    }
    priors_path = base / "derived" / "priors" / "role_priors.json"
    priors_path.parent.mkdir(parents=True, exist_ok=True)
    save_json(priors_path, role_priors)
    return {**inventory, "written": True, "path": str(destination)}


def role_priors(inventory: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the ``host -> {role, score}`` view of an inventory.

    Args:
        inventory: ``reference-azure-assets/v1`` document.

    Returns:
        Mapping of asset name to its role and score.
    """
    hosts: dict[str, dict[str, Any]] = {}
    for asset in inventory.get("assets", []) or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name", "") or "")
        if name:
            hosts[name] = {"role": str(asset.get("role", "")), "score": float(asset.get("score", 0.0) or 0.0)}
    return hosts
