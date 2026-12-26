"""Consequence taxonomy and deterministic approval routing contracts."""

from __future__ import annotations

from pathlib import Path

from modules import capability_manifest, consequence, orchestrator_config
from modules.chain_approval import PendingStore
from modules.chain_registry import Chain, ChainStep, validate_chain
from modules.chain_runner import ChainRunner


def test_classify_command_taxonomy():
    assert consequence.classify_command("nmap -sV 10.10.10.5") == "noise"
    assert consequence.classify_command("systemctl restart samba") == "disruptive"
    assert consequence.classify_command("rm -rf /srv/data") == "destructive"
    assert consequence.classify_command("echo hello") == "none"
    assert consequence.requires_human_approval("rm -rf /srv/data") is True
    assert consequence.requires_human_approval("nmap -sV 10.10.10.5") is False


def test_defaults_exposed_in_orchestrator_fallback():
    integrity = orchestrator_config.loop_intel_config("execution_integrity")
    assert integrity["enabled"] is True and integrity["mode"] == "enforce"
    cls = orchestrator_config.loop_intel_config("consequence_approval")
    assert cls["enabled"] is True
    assert set(cls["gated_classes"]) == {"disruptive", "destructive"}


def test_pending_store_records_consequence_and_policy(tmp_path: Path):
    store = PendingStore(tmp_path)
    destructive = store.create("chain", "drop", "rm -rf /srv/data", consequence_class="")
    assert destructive["consequence_class"] == "destructive"
    assert destructive["approval_policy"] == "gate"
    noise = store.create("chain", "scan", "nmap -sV 10.10.10.5")
    assert noise["consequence_class"] == "noise"
    assert noise["approval_policy"] == "auto"
    audit = (tmp_path / "chain_audit.jsonl").read_text(encoding="utf-8")
    assert "consequence_class" in audit and "approval_policy" in audit


def test_chain_step_consequence_class_routes_through_approval_gate():
    denied_calls: list[str] = []

    def executor(command: str) -> str:
        denied_calls.append(command)
        return "ok"

    chain = Chain(
        name="consequence_demo",
        steps=[ChainStep(id="wipe", run="rm -rf /srv/data", consequence_class="destructive")],
    )
    denied = ChainRunner(chain, executor=executor, retry_backoff=0).run()
    assert denied.steps[0].status == "denied"
    assert denied_calls == []

    granted_calls: list[str] = []

    def granted_executor(command: str) -> str:
        granted_calls.append(command)
        return "ok"

    granted = ChainRunner(
        chain,
        executor=granted_executor,
        retry_backoff=0,
        approver=lambda step_id, command: True,
    ).run()
    assert granted.steps[0].status == "ok"
    assert granted_calls == ["rm -rf /srv/data"]


def test_chain_registry_validates_consequence_class():
    assert validate_chain(
        {"name": "ok", "steps": [{"run": "x", "consequence_class": "disruptive"}]},
        filename="ok",
    ) == []
    errors = validate_chain(
        {"name": "bad", "steps": [{"run": "x", "consequence_class": "apocalyptic"}]},
        filename="bad",
    )
    assert any("consequence_class" in error for error in errors)


def test_capability_manifest_declares_and_filters_consequence(tmp_path: Path):
    directory = tmp_path / "addons"
    directory.mkdir()
    (directory / "wiper.yaml").write_text(
        "name: wiper\n"
        "description: wipe test\n"
        "enabled: true\n"
        "os: linux\n"
        "category: 03. Exploitation\n"
        "module_type: exploit\n"
        "capability:\n"
        "  id: impact.wipe_data\n"
        "  permissions: [local_exec]\n"
        "  platforms: [linux]\n"
        "  evidence: [files]\n"
        "  consequence_class: destructive\n"
        "  tests: [tests/test_consequence_approval.py]\n",
        encoding="utf-8",
    )
    matrix = capability_manifest.build_matrix([directory])
    assert matrix["problems"] == []
    entry = matrix["capabilities"][0]
    assert entry["consequence_class"] == "destructive"
    assert capability_manifest.discover(matrix, consequence_class="destructive")[0]["addon"] == "wiper"
    assert capability_manifest.discover(matrix, consequence_class="noise") == []


def test_capability_manifest_rejects_unknown_consequence(tmp_path: Path):
    directory = tmp_path / "addons"
    directory.mkdir()
    (directory / "bad.yaml").write_text(
        "name: bad\ndescription: bad\nos: linux\ncapability:\n  id: x.bad\n  consequence_class: mega\n",
        encoding="utf-8",
    )
    _entries, problems = capability_manifest.load_capabilities([directory])
    assert any("unknown consequence_class" in problem["error"] for problem in problems)
