"""Tests for the beacon mutation engine, recipes, sandbox, oracle and fallback."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules import lazy_handoff
from modules.beacon_mutation import recipes, sandbox
from modules.beacon_mutation.oracle import LabOracle, OracleDecision, StaticPrefilter
from modules.beacon_mutation.recipes import (
    SCHEMA_ID,
    RecipeStore,
    RecipeValidationError,
    apply_unified_diff,
    render_recipe,
    validate_recipe,
)
from modules.beacon_mutation.sandbox import CandidateArtifacts, SandboxBuilder
from modules.beacon_mutation.service import MutationEngine, fallback_enabled


def _recipe(**overrides):
    data = {
        "schema": SCHEMA_ID,
        "id": "test_recipe",
        "description": "test",
        "params": {
            "anti_analysis": {"skip_debugger": 1, "allow_vm_build": True, "lab_insecure_tls": True},
            "sleep_base_ms": 7000,
            "min_jitter_pct": 20,
            "max_jitter_pct": 40,
        },
        "randomize": True,
    }
    data.update(overrides)
    return validate_recipe(data)


def test_recipe_validation_rejects_unknown_and_unsafe_values():
    with pytest.raises(RecipeValidationError):
        _recipe(params={"dangerous": 1})
    with pytest.raises(RecipeValidationError):
        _recipe(params={"malleable_route": "no-slash"})
    with pytest.raises(RecipeValidationError):
        _recipe(params={"xor_key_hex": "0xGG"})
    with pytest.raises(RecipeValidationError):
        _recipe(
            patches=[
                {
                    "path": "../evil.c",
                    "sha256": "0" * 64,
                    "diff": "--- a/x\n+++ b/x\n",
                }
            ]
        )


def test_render_recipe_keeps_seed_reproducible_and_varies_nonce():
    recipe = _recipe()
    first = render_recipe(recipe, seed="deadbeef")
    second = render_recipe(recipe, seed="deadbeef")
    other = render_recipe(recipe, seed="cafebabe")
    assert first.nonce == second.nonce
    assert first.nonce != other.nonce
    assert first.params["xor_key_hex"] == second.params["xor_key_hex"]
    assert first.params["anti_analysis"]["skip_debugger"] == 1
    assert first.env["AA_SKIP_DEBUGGER"] == "1"
    assert first.env["AA_LAB_CFLAGS"] == "-DLZ_ALLOW_VM -DLZ_LAB_INSECURE_TLS"


def test_apply_unified_diff_and_patch_hash_guard(tmp_path):
    source = tmp_path / "gen_beacon.sh"
    original = "line one\nline two\nline three\n"
    source.write_text(original, encoding="utf-8")
    digest = hashlib.sha256(original.encode()).hexdigest()
    diff = "--- a/gen_beacon.sh\n+++ b/gen_beacon.sh\n@@ -1,3 +1,3 @@\n line one\n-line two\n+line TWO\n line three\n"
    recipe = _recipe(
        patches=[{"path": "gen_beacon.sh", "sha256": digest, "diff": diff}]
    )
    patched = recipes.apply_patches(tmp_path, recipe.patches)
    assert patched == ["gen_beacon.sh"]
    assert source.read_text(encoding="utf-8") == "line one\nline TWO\nline three\n"
    with pytest.raises(RecipeValidationError):
        recipes.apply_patches(tmp_path, recipe.patches)
    assert apply_unified_diff("a\nb\n", "@@ -2,1 +2,1 @@\n-b\n+c\n") == "a\nc\n"


def test_inject_nonce_changes_generated_script_only(tmp_path):
    script = tmp_path / "gen_beacon.sh"
    script.write_text(
        "cat > /dev/null <<'SRC'\n#define PSAPI_VERSION 2\n#define C2_PATH L\"/s/beacon_windows.enc\"\nSRC\n",
        encoding="utf-8",
    )
    recipes.inject_build_nonce(tmp_path, "0123456789abcdef")
    text = script.read_text(encoding="utf-8")
    assert text.count('LZ_BUILD_NONCE') == 2
    assert "0123456789abcdef" in text
    with pytest.raises(RecipeValidationError):
        recipes.inject_build_nonce(tmp_path, "not-hex")


def test_sandbox_builds_without_touching_live_tree(tmp_path):
    live_root = tmp_path / "repo"
    beacon = live_root / "external" / ".exploit" / "beacon"
    beacon.mkdir(parents=True)
    for name in sandbox.SOURCE_FILES:
        if name == "gen_beacon.sh":
            content = (
                "#!/bin/bash\n"
                "set -euo pipefail\n"
                "cat > /dev/null <<'SRC'\n"
                "#define PSAPI_VERSION 2\n"
                "#define C2_PATH L\"/s/beacon_windows.enc\"\n"
                "SRC\n"
                "OUT=beacon.exe\n"
                "CID=lazyown_auto\n"
                "while [ $# -gt 0 ]; do\n"
                "  case \"$1\" in\n"
                "    --output) OUT=\"$2\"; shift 2;;\n"
                "    --client-id) CID=\"$2\"; shift 2;;\n"
                "    *) shift;;\n"
                "  esac\n"
                "done\n"
                "printf 'MZ' > \"$OUT\"\n"
                "printf 'STUB' > stub.exe\n"
                "printf 'ENC' > beacon.enc\n"
                "printf '{\"name\":\"%s\",\"runtime_client_id\":true}' \"$CID\" > \"implant_config_${CID}.json\"\n"
            )
        else:
            content = f"# {name}\n"
        (beacon / name).write_text(content, encoding="utf-8")
    (beacon / "bof").mkdir()
    (beacon / "bof" / "keep.txt").write_text("bof", encoding="utf-8")
    live_sessions = tmp_path / "sessions"
    live_sessions.mkdir()
    (live_sessions / "key.aes").write_bytes(b"a" * 64)
    (tmp_path / "repo" / ".c2_credentials.txt").write_text("USERNAME=admin\nPASSWORD=secret\n", encoding="utf-8")
    original = (beacon / "gen_beacon.sh").read_text(encoding="utf-8")
    store = RecipeStore(root=tmp_path / "mutation_state", seeds_dir=tmp_path / "seeds")
    builder = SandboxBuilder(live_root=live_root, store=store, build_timeout_s=30)
    recipe = _recipe()
    payload = {
        "lhost": "192.168.56.1",
        "c2_bind_address": "192.168.56.1",
        "c2_port": 4444,
        "http_port": 8080,
        "beacon_client_id": "beacon_x",
    }
    candidate = builder.prepare(
        recipe,
        payload,
        live_sessions,
        "run1",
        "cand01",
        seed="deadbeef",
    )
    assert candidate.beacon_path.is_file()
    assert candidate.encrypted_path.name == "beacon_windows.enc"
    assert candidate.client_id.startswith("beacon_x")
    assert candidate.nonce == render_recipe(recipe, seed="deadbeef").nonce
    assert (beacon / "gen_beacon.sh").read_text(encoding="utf-8") == original
    sandbox_payload = json.loads((candidate.workspace / "payload.json").read_text(encoding="utf-8"))
    assert sandbox_payload["anti_analysis"]["skip_debugger"] == 1
    config = json.loads(candidate.config_path.read_text(encoding="utf-8"))
    assert config["name"] == candidate.client_id


def _candidate(tmp_path: Path, with_upx: bool = False) -> CandidateArtifacts:
    workspace = tmp_path / "work"
    artifacts = workspace / "artifacts"
    artifacts.mkdir(parents=True)
    beacon = artifacts / "beacon.exe"
    beacon.write_bytes(b"UPX!" if with_upx else b"MZsafe")
    stub = artifacts / "stub.exe"
    stub.write_bytes(b"STUB")
    enc = artifacts / "beacon_windows.enc"
    enc.write_bytes(b"ENC")
    config = artifacts / "implant_config_windows.json"
    config.write_text('{"name": "lazyown_auto"}', encoding="utf-8")
    return CandidateArtifacts(
        candidate_id="cand01",
        recipe_id="test_recipe",
        seed="deadbeef",
        nonce="0123456789abcdef",
        workspace=workspace,
        source_dir=workspace,
        artifacts_dir=artifacts,
        beacon_path=beacon,
        stub_path=stub,
        encrypted_path=enc,
        config_path=config,
        client_id="lazyown_auto_x",
        output_name="beacon.exe",
        source_hashes={},
    )


def test_static_prefilter_blocks_packer_and_accepts_clean(tmp_path):
    clean = StaticPrefilter().scan(_candidate(tmp_path / "clean"))
    assert clean["ok"] is True
    packed = StaticPrefilter().scan(_candidate(tmp_path / "packed", with_upx=True))
    assert packed["ok"] is False
    assert any("UPX!" in reason for reason in packed["blocking"])


def test_lab_oracle_accepts_clean_candidate_and_rejects_detection(tmp_path, monkeypatch):
    class FakeWinBox:
        def vm_status(self):
            return {"state": "running", "ip": "192.168.56.10"}

        def ensure_vm_running(self):
            return {"success": True, "ip": "192.168.56.10"}

        def run_cli(self, args, timeout=300, **kwargs):
            if args[:1] == ["eventlogs"]:
                return {"ok": True, "output": "No threats found"}
            if args[:2] == ["snapshot", "create"]:
                return {"ok": True, "output": "created"}
            if args[:1] == ["snapshot"]:
                return {"ok": True, "output": "lzmut-base\nclean"}
            if args[:2] == ["snapshot", "restore"]:
                return {"ok": True, "output": "restored"}
            return {"ok": True, "output": "ok"}

    profile = SimpleNamespace(
        name="defender",
        platform="windows",
        verify_cmd="sc query WinDefend",
        detect_cmd="",
        detect_patterns=(),
    )
    oracle = LabOracle(
        target="192.168.56.10",
        sessions_dir=tmp_path / "sessions",
        payload={"rhost": "192.168.56.10"},
        edr_name="defender",
        winbox_module=FakeWinBox(),
        use_snapshot=True,
    )
    monkeypatch.setattr(oracle, "_edr_profile", lambda: profile)
    monkeypatch.setattr(oracle, "_wait_checkin", lambda candidate, log: {"ok": True, "client_id": candidate.client_id})
    monkeypatch.setattr(
        oracle,
        "_run_beacon_loop",
        lambda candidate, log: {
            "verdict": "success",
            "rounds_run": 1,
            "records_seen": 2,
            "commands_queued": ["whoami"],
            "notes": [],
        },
    )
    monkeypatch.setattr(StaticPrefilter, "scan", lambda self, candidate: {"ok": True, "blocking": [], "findings": []})
    accepted = oracle.evaluate(_candidate(tmp_path / "ok"), log=lambda _text: None)
    assert accepted.accepted is True
    assert accepted.checkin is True

    monkeypatch.setattr(
        oracle,
        "parse_detection",
        lambda output, command_ok=True, extra_patterns=(): {
            "detected": True,
            "uncertain": False,
            "alerts": ["WinDefend blocked beacon.exe"],
            "output": "",
        },
    )
    detected = oracle.evaluate(_candidate(tmp_path / "bad"), log=lambda _text: None)
    assert detected.accepted is False
    assert detected.detected is True
    assert any("EDR detected" in reason for reason in detected.reasons)


def test_oracle_parse_detection_clean_and_alerts(tmp_path):
    oracle = LabOracle(target="192.168.56.10", sessions_dir=tmp_path, payload={})
    assert oracle.parse_detection("No threats found")["detected"] is False
    bad = oracle.parse_detection("Microsoft Defender Antivirus quarantined beacon.exe")
    assert bad["detected"] is True
    assert bad["alerts"]
    assert oracle.parse_detection("", command_ok=False)["uncertain"] is True
    custom = oracle.parse_detection("Threat Name: Trojan", extra_patterns=("Threat Name",))
    assert custom["detected"] is True


def test_mutation_engine_promotes_accepted_recipe_and_records_journal(tmp_path, monkeypatch):
    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    recipe = _recipe()
    store.seeds_dir.mkdir(parents=True)
    from modules.beacon_mutation.recipes import save_recipe

    save_recipe(recipe, store.seeds_dir / "test_recipe.yaml")

    class FakeBuilder:
        def prepare(self, recipe, payload, sessions_dir, run_id, candidate_id, seed=None):
            return _candidate(tmp_path / f"{run_id}_{candidate_id}")

    class FakeOracle:
        def evaluate(self, candidate, log, baseline=None):
            return OracleDecision(
                accepted=True,
                static={"ok": True},
                checkin=True,
                beacon_loop_verdict="success",
                records_seen=3,
                commands_queued=("whoami",),
            )

    engine = MutationEngine(
        store=store,
        builder=FakeBuilder(),
        oracle_factory=lambda **kwargs: FakeOracle(),
        log=lambda _text: None,
    )
    report = engine.run(
        target="192.168.56.10",
        payload={"rhost": "192.168.56.10"},
        sessions_dir=tmp_path / "sessions",
    )
    assert report.accepted is True
    assert report.profile_id == "test_recipe"
    assert (store.profiles_dir / "test_recipe.yaml").is_file()
    journal = store.reports_dir / f"{report.run_id}.jsonl"
    assert journal.is_file()
    row = json.loads(journal.read_text(encoding="utf-8").splitlines()[0])
    assert row["decision"]["accepted"] is True


def test_mutation_engine_budget_stops_and_invalid_llm_proposal_is_ignored(tmp_path):
    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    recipe = _recipe()
    store.seeds_dir.mkdir(parents=True)
    from modules.beacon_mutation.recipes import save_recipe

    save_recipe(recipe, store.seeds_dir / "test_recipe.yaml")

    class FakeBuilder:
        def prepare(self, recipe, payload, sessions_dir, run_id, candidate_id, seed=None):
            return _candidate(tmp_path / f"{run_id}_{candidate_id}")

    class FakeOracle:
        def evaluate(self, candidate, log, baseline=None):
            return OracleDecision(accepted=False, reasons=("blocked",))

    engine = MutationEngine(
        store=store,
        builder=FakeBuilder(),
        oracle_factory=lambda **kwargs: FakeOracle(),
        llm_complete=lambda prompt, tokens: "not: [valid",
        max_candidates=2,
        log=lambda _text: None,
    )
    report = engine.run(
        target="192.168.56.10",
        payload={"rhost": "192.168.56.10"},
        sessions_dir=tmp_path / "sessions",
    )
    assert report.accepted is False
    assert len(report.candidates) == 1


def test_fallback_flag_and_handoff_stage_order(tmp_path, monkeypatch):
    assert fallback_enabled({"loop_windows_mutation_fallback": True}) is True
    assert fallback_enabled({}) is False
    calls: list[str] = []

    def fail(name):
        def _inner(*args, **kwargs):
            calls.append(name)
            return False

        return _inner

    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_agent", fail("agent_beacon"))
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_loader", fail("compressloader"))
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_cve22077", fail("CVE-2022-22077"))
    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_only", fail("beacon.exe"))

    def mutation(payload, tlog, sessions_dir, target, client_id=""):
        calls.append("mutation")
        return True

    monkeypatch.setattr(lazy_handoff, "_deploy_windows_beacon_mutation", mutation)
    monkeypatch.setattr(lazy_handoff, "_live_beacon_client", lambda *args, **kwargs: "")
    monkeypatch.setattr(lazy_handoff, "_wait_for_beacon_client", lambda *args, **kwargs: "beacon_x")
    monkeypatch.setattr(lazy_handoff, "_handoff_client_id", lambda target: "beacon_x")
    result = lazy_handoff._deliver_windows_beacon(
        {"loop_beacon_handoff": True},
        lambda _text: None,
        tmp_path,
        "192.168.56.10",
        1.0,
    )
    assert result == "beacon_x"
    assert calls == ["agent_beacon", "compressloader", "CVE-2022-22077", "beacon.exe", "mutation"]


def test_deploy_windows_beacon_mutation_respects_flag(monkeypatch, tmp_path):
    assert (
        lazy_handoff._deploy_windows_beacon_mutation(
            {"loop_windows_mutation_fallback": False},
            lambda _text: None,
            tmp_path,
            "192.168.56.10",
            "beacon_x",
        )
        is False
    )
    called = []
    monkeypatch.setattr(
        "modules.beacon_mutation.service.run_windows_mutation_fallback",
        lambda *args, **kwargs: called.append(kwargs) or True,
    )
    assert (
        lazy_handoff._deploy_windows_beacon_mutation(
            {"loop_windows_mutation_fallback": True},
            lambda _text: None,
            tmp_path,
            "192.168.56.10",
            "beacon_x",
        )
        is True
    )
    assert called and called[0]["client_id"] == "beacon_x"


def test_edr_catalog_loads_optional_detection_contract():
    from modules import edr_catalog

    catalog = edr_catalog.load_catalog()
    assert "defender" in catalog
    defender = catalog["defender"]
    assert defender.detect_cmd.startswith("powershell")
    assert defender.detect_patterns


def test_mutation_fallback_flag_is_orchestrator_config_field():
    from cli.orchestrator_assets_common import CONFIG_FIELDS

    fields = {field.key: field for field in CONFIG_FIELDS}
    assert fields["loop_windows_mutation_fallback"].kind == "bool"
    assert fields["loop_windows_mutation_fallback"].placeholder == "false"


def test_deploy_artifact_uses_edr_transport_and_recipe_anti_env(monkeypatch, tmp_path):
    from modules.beacon_mutation import service
    from modules.beacon_mutation.recipes import validate_recipe

    calls = {"upload": [], "exec": []}

    class Machine:
        transport = "winbox"
        ip = "192.168.122.59"

    def fake_upload(machine, local, guest, payload, *a, **kw):
        calls["upload"].append((machine.transport, str(local), guest))
        return True, "uploaded"

    def fake_exec(machine, script, timeout, payload, *a, **kw):
        calls["exec"].append((machine.transport, script, timeout))
        return True, "ok"

    monkeypatch.setattr("modules.edr_targets.guest_upload", fake_upload)
    monkeypatch.setattr("modules.edr_targets.guest_exec_powershell", fake_exec)
    artifact = CandidateArtifacts(
        candidate_id="cand_01",
        recipe_id="recipe",
        source_hashes={},
        client_id="lzmut_test_01",
        seed="deadbeef",
        nonce="n",
        workspace=tmp_path,
        source_dir=tmp_path,
        artifacts_dir=tmp_path,
        beacon_path=tmp_path / "beacon.exe",
        stub_path=tmp_path / "stub.exe",
        encrypted_path=tmp_path / "beacon_windows.enc",
        config_path=tmp_path / "implant_config.json",
        output_name="beacon.exe",
    )
    artifact.beacon_path.write_bytes(b"MZ")
    recipe = validate_recipe(
        {
            "schema": SCHEMA_ID,
            "id": "recipe",
            "description": "d",
            "params": {"anti_analysis": {"skip_debugger": 1, "skip_bios": 1}},
            "randomize": True,
        }
    )
    ok = service._deploy_artifact_to_guest(
        artifact,
        {"anti_analysis": {"skip_ram": 0}},
        recipe,
        lambda _text: None,
        Machine(),
    )
    assert ok is True
    assert calls["upload"] == [("winbox", str(artifact.beacon_path), "C:\\Windows\\Temp\\lzmut_test_01.exe")]
    script = calls["exec"][0][1]
    assert "$env:AA_SKIP_DEBUGGER='1'" in script
    assert "$env:AA_SKIP_BIOS='1'" in script
    assert "$env:AA_SKIP_UPTIME='0'" in script
    assert "$env:AA_SKIP_RAM='0'" in script


def test_fallback_profile_deploy_preserves_exact_handoff_client_id(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from modules.beacon_mutation import service

    profile = _recipe(id="profile_recipe")
    captured = {}

    class Builder:
        def prepare(self, recipe, payload, sessions_dir, run_id, candidate_id, **kwargs):
            captured["recipe"] = recipe
            captured["payload"] = dict(payload)
            return SimpleNamespace(client_id=payload["beacon_client_id"])

    class Machine:
        transport = "winbox"
        ip = "192.168.122.59"
        name = "WinBox"

    monkeypatch.setattr("modules.edr_targets.resolve_machine", lambda target, payload: (Machine(), ""))
    monkeypatch.setattr("modules.edr_targets.prepare_payload_for_machine", lambda machine, payload: dict(payload))
    monkeypatch.setattr(service, "_deploy_artifact_to_guest", lambda *args, **kwargs: True)
    logs: list[str] = []
    ok = service.run_windows_mutation_fallback(
        {"loop_windows_mutation_fallback": True, "rhost": "192.168.122.59"},
        logs.append,
        tmp_path,
        "192.168.122.59",
        client_id="lzfb_exact_id",
        store=SimpleNamespace(latest_profile=lambda: profile),
        builder=Builder(),
    )
    assert ok is True
    assert captured["recipe"].params["client_id_suffix"] == ""
    assert captured["payload"]["beacon_client_id"] == "lzfb_exact_id"
    assert any("deploying promoted profile" in line for line in logs)
