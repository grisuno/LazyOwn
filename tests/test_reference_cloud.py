"""Contract tests for Azure state extraction from the reference corpus."""

from __future__ import annotations

import json

from modules import reference_cloud


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _seed(root):
    state = root / "raw" / "Azure Logs" / "azure-state" / "prod"
    _write(
        state / "vms.json",
        [
            {
                "id": "/subscriptions/s/resourceGroups/RG/providers/Microsoft.Compute/virtualMachines/dc01",
                "name": "dc01",
                "location": "east",
                "identity": {"type": "SystemAssigned"},
            },
            {
                "id": "/subscriptions/s/resourceGroups/RG/providers/Microsoft.Compute/virtualMachines/ws01",
                "name": "ws01",
                "location": "east",
            },
            {
                "id": "/subscriptions/s/resourceGroups/RG/providers/Microsoft.Compute/virtualMachines/k8s01",
                "name": "k8s01",
                "location": "east",
            },
        ],
    )
    _write(
        state / "keyvaults.json",
        [
            {
                "id": "/subscriptions/s/resourceGroups/RG/providers/Microsoft.KeyVault/vaults/kv",
                "name": "kv",
                "location": "east",
            }
        ],
    )
    _write(
        state / "role-assignments.json",
        [
            {
                "id": "1",
                "principalName": "owner@x",
                "principalType": "User",
                "roleDefinitionId": "/x/roleDefinitions/8e3af657-a8ff-443c-a75c-2fe8c4bcb635",
                "scope": "/",
            },
            {
                "id": "2",
                "principalName": "reader@x",
                "principalType": "User",
                "roleDefinitionId": "/x/roleDefinitions/acdd72a7-3385-48ef-bd42-f606fba81ae7",
                "scope": "/",
            },
            {
                "id": "3",
                "principalName": "sp",
                "principalType": "ServicePrincipal",
                "roleDefinitionId": "/x/roleDefinitions/00482a5a-887f-4fb3-b363-3b7fe8e74483",
                "scope": "/",
            },
        ],
    )
    _write(
        state / "nsgs.json",
        [
            {
                "id": "n",
                "securityRules": [
                    {"direction": "Inbound", "access": "Allow"},
                    {"direction": "Inbound", "access": "Allow"},
                    {"direction": "Inbound", "access": "Deny"},
                ],
            }
        ],
    )


def test_classify_host_roles():
    assert reference_cloud.classify_host("dc01") == "domain_controller"
    assert reference_cloud.classify_host("CA02") == "certificate_authority"
    assert reference_cloud.classify_host("k8s02") == "kubernetes"
    assert reference_cloud.classify_host("fs01") == "file_server"
    assert reference_cloud.classify_host("egress01") == "egress_proxy"
    assert reference_cloud.classify_host("ws07") == "workstation"
    assert reference_cloud.classify_host("mystery") == "unknown"


def test_role_name_for_definition():
    assert reference_cloud.role_name_for_definition("8e3af657-a8ff-443c-a75c-2fe8c4bcb635") == "Owner"
    assert (
        reference_cloud.role_name_for_definition("/x/roleDefinitions/4633458b-17de-408a-b874-0445c86b69e6")
        == "Key Vault Secrets User"
    )
    assert reference_cloud.role_name_for_definition("deadbeef") == ""


def test_ingest_builds_inventory_and_priors(tmp_path):
    _seed(tmp_path)
    inventory = reference_cloud.ingest_azure_state(tmp_path)
    assert inventory["written"] is True
    roles = {asset["name"]: asset["role"] for asset in inventory["assets"]}
    assert roles["dc01"] == "domain_controller"
    assert roles["k8s01"] == "kubernetes"
    assert roles["ws01"] == "workstation"
    assert roles["kv"] == "key_vault"
    assert inventory["privileged_principals"] == 2
    assert inventory["network"] == {"security_groups": 1, "security_rules": 3, "allow_inbound": 2}
    assert (tmp_path / "derived" / "assets" / "azure.json").is_file()
    priors = json.loads((tmp_path / "derived" / "priors" / "role_priors.json").read_text(encoding="utf-8"))
    assert priors["schema"] == reference_cloud.SCHEMA_ROLE_PRIORS
    assert priors["hosts"]["dc01"]["score"] == 1.0


def test_ingest_without_snapshots_is_noop(tmp_path):
    inventory = reference_cloud.ingest_azure_state(tmp_path)
    assert inventory["written"] is False
    assert inventory["assets"] == []


def test_role_priors_view():
    priors = reference_cloud.role_priors(
        {"assets": [{"name": "dc01", "role": "domain_controller", "score": 1.0}, {"name": ""}]}
    )
    assert priors == {"dc01": {"role": "domain_controller", "score": 1.0}}
