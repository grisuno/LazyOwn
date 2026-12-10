"""Capability-proof contract: schema, validation, matrix and discovery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from modules import capability_manifest, orchestrator_config


def _addon(directory: Path, name: str, capability: str = "", extra: str = "") -> Path:
    path = directory / f"{name}.yaml"
    body = (
        f"name: {name}\n"
        "description: test addon\n"
        "enabled: true\n"
        "os: linux\n"
        "category: 01. Reconnaissance\n"
        "module_type: scanner\n"
        f"{extra}"
    )
    if capability:
        body += "capability:\n" + capability
    path.write_text(body, encoding="utf-8")
    return path


VALID = """  id: recon.example_scan
  permissions: [network_egress, dns_queries]
  platforms: [linux]
  dependencies: [binary:example]
  evidence: [hosts, ports]
  tests: [tests/test_capability_manifest.py]
  scope:
    requires_target: true
    touches_network: true
    destructive: false
"""


@pytest.fixture()
def addon_dir(tmp_path):
    directory = tmp_path / "addons"
    directory.mkdir()
    return directory


def test_matrix_reads_declared_proofs(addon_dir):
    _addon(addon_dir, "example", VALID)
    _addon(addon_dir, "plain")
    matrix = capability_manifest.build_matrix([addon_dir])
    assert matrix["schema"] == capability_manifest.SCHEMA_MATRIX
    assert matrix["addons_scanned"] == 2
    assert matrix["declared"] == 1
    assert matrix["missing"] == ["plain"]
    entry = matrix["capabilities"][0]
    assert entry["addon"] == "example"
    assert entry["id"] == "recon.example_scan"
    assert entry["platforms"] == ["linux"]
    assert matrix["permissions"] == ["dns_queries", "network_egress"]
    assert matrix["problems"] == []


def test_platforms_inherit_addon_os(addon_dir):
    _addon(addon_dir, "example", VALID.replace("  platforms: [linux]\n", ""))
    entries, problems = capability_manifest.load_capabilities([addon_dir])
    assert problems == []
    assert entries[0].platforms == ("linux",)


@pytest.mark.parametrize(
    ("capability", "needle"),
    [
        ("  id: Bad-ID\n", "dotted lower-case"),
        ("  id: recon.x\n  permissions: [root_everything]\n", "unknown permissions"),
        ("  id: recon.x\n  platforms: [solaris]\n", "unknown platforms"),
        ("  id: recon.x\n  dependencies: [exe:tool]\n", "kind:name"),
        ("  id: recon.x\n  evidence: [vibes]\n", "unknown evidence kinds"),
        ("  id: recon.x\n  scope: {root: true}\n", "unknown scope keys"),
        ("  id: recon.x\n  scope: {destructive: yes_please}\n", "must be a boolean"),
        ("  id: recon.x\n  tests: [tests/test_does_not_exist.py]\n", "does not exist"),
        ("  id: recon.x\n  tests: [../../../etc/passwd]\n", "escapes the repository"),
    ],
)
def test_invalid_proofs_are_reported(addon_dir, capability, needle):
    _addon(addon_dir, "bad", capability)
    _entries, problems = capability_manifest.load_capabilities([addon_dir])
    assert any(needle in problem["error"] for problem in problems)


def test_duplicate_capability_ids_are_reported(addon_dir):
    _addon(addon_dir, "one", VALID)
    _addon(addon_dir, "two", VALID)
    _entries, problems = capability_manifest.load_capabilities([addon_dir])
    assert any("declared by 2 addons" in problem["error"] for problem in problems)


def test_require_declaration_flags_missing_proofs(addon_dir, monkeypatch):
    _addon(addon_dir, "plain")
    monkeypatch.setattr(
        orchestrator_config,
        "capabilities_config",
        lambda: {"enabled": True, "require_declaration": True, "extra_permissions": [], "extra_evidence": []},
    )
    report = capability_manifest.validate([addon_dir])
    assert report["ok"] is False
    assert any("no capability proof" in error for error in report["errors"])


def test_discover_filters_by_capability(addon_dir):
    _addon(addon_dir, "example", VALID)
    _addon(
        addon_dir,
        "offline",
        "  id: recon.offline_read\n  permissions: [file_read]\n  platforms: [windows]\n"
        "  evidence: [files]\n  scope: {touches_network: false}\n",
    )
    matrix = capability_manifest.build_matrix([addon_dir])
    assert [row["addon"] for row in capability_manifest.discover(matrix, permission="dns_queries")] == ["example"]
    assert [row["addon"] for row in capability_manifest.discover(matrix, platform="windows")] == ["offline"]
    assert [row["addon"] for row in capability_manifest.discover(matrix, evidence="files")] == ["offline"]
    assert [row["addon"] for row in capability_manifest.discover(matrix, scope="touches_network")] == ["example"]
    assert capability_manifest.discover(matrix, permission="packet_capture") == []


def test_extra_vocabularies_come_from_config(addon_dir, monkeypatch):
    _addon(addon_dir, "example", "  id: recon.custom\n  permissions: [custom_perm]\n  evidence: [custom_evidence]\n")
    monkeypatch.setattr(
        orchestrator_config,
        "capabilities_config",
        lambda: {
            "enabled": True,
            "require_declaration": False,
            "extra_permissions": ["custom_perm"],
            "extra_evidence": ["custom_evidence"],
        },
    )
    entries, problems = capability_manifest.load_capabilities([addon_dir])
    assert problems == []
    assert entries[0].id == "recon.custom"


def test_export_matrix_is_atomic_and_configurable(addon_dir, monkeypatch, tmp_path):
    _addon(addon_dir, "example", VALID)
    target = tmp_path / "matrix.json"
    monkeypatch.setattr(
        orchestrator_config,
        "capabilities_config",
        lambda: {
            "enabled": True,
            "require_declaration": False,
            "matrix_path": str(target),
            "extra_permissions": [],
            "extra_evidence": [],
        },
    )
    assert capability_manifest.matrix_path() == target
    written = capability_manifest.export_matrix(dirs=[addon_dir])
    assert written == target
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["declared"] == 1


def test_shipped_catalogue_proofs_are_valid():
    report = capability_manifest.validate()
    assert report["errors"] == []
    assert report["declared"] >= 4


def test_mcp_tool_declares_and_dispatches(monkeypatch):
    pytest.importorskip("mcp")
    import importlib

    skills = Path(__file__).resolve().parent.parent / "skills"
    monkeypatch.syspath_prepend(str(skills))
    module = importlib.import_module("mcp_tools.capabilities")

    class Ctx:
        def text(self, name, content):
            return [content]

    result = module.handle({"action": "discover", "permission": "dns_queries"}, "lazyown_capabilities", Ctx())
    data = json.loads(result[0])
    assert any(row["addon"] == "amass" for row in data["capabilities"])
    summary = json.loads(module.handle({}, "lazyown_capabilities", Ctx())[0])
    assert summary["declared"] >= 4
