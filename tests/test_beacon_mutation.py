"""Tests for the beacon mutation engine, recipes, sandbox, oracle and fallback."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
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
    recipe = _recipe(patches=[{"path": "gen_beacon.sh", "sha256": digest, "diff": diff}])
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
    assert text.count("LZ_BUILD_NONCE") == 2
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
                '#define C2_PATH L"/s/beacon_windows.enc"\n'
                "SRC\n"
                "OUT=beacon.exe\n"
                "CID=lazyown_auto\n"
                "while [ $# -gt 0 ]; do\n"
                '  case "$1" in\n'
                '    --output) OUT="$2"; shift 2;;\n'
                '    --client-id) CID="$2"; shift 2;;\n'
                "    *) shift;;\n"
                "  esac\n"
                "done\n"
                "printf 'MZ' > \"$OUT\"\n"
                "printf 'STUB' > stub.exe\n"
                "printf 'ENC' > beacon.enc\n"
                'printf \'{"name":"%s","runtime_client_id":true}\' "$CID" > "implant_config_${CID}.json"\n'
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


class FakeLabWinBox:
    def __init__(
        self,
        *,
        canary_detected: bool = True,
        candidate_detected: bool = False,
        candidate_unverified: bool = False,
        ground_truth_seen: bool = True,
        health_output: str = "TELEMETRY_READY",
    ) -> None:
        self.canary_detected = canary_detected
        self.candidate_detected = candidate_detected
        self.candidate_unverified = candidate_unverified
        self.ground_truth_seen = ground_truth_seen
        self.health_output = health_output
        self.canary_active = False
        self.candidate_active = False
        self.restores = 0

    def vm_status(self):
        return {"state": "running", "ip": "192.168.56.10"}

    def ensure_vm_running(self):
        return {"success": True, "ip": "192.168.56.10"}

    def run_cli(self, args, timeout=300, **kwargs):
        if args[:1] == ["eventlogs"]:
            if self.candidate_active:
                if self.candidate_unverified:
                    return {"ok": False, "output": ""}
                if self.candidate_detected:
                    return {"ok": True, "output": "Microsoft Defender detected beacon.exe"}
            if self.canary_active:
                if self.canary_detected:
                    return {"ok": True, "output": "Microsoft Defender quarantined lz_canary_eicar.com"}
                return {"ok": True, "output": "No threats found"}
            return {"ok": True, "output": "No threats found"}
        if args[:1] == ["snapshot"]:
            if len(args) == 1:
                return {"ok": True, "output": "lzmut-base\nclean"}
            return {"ok": True, "output": "created"}
        if args[:2] == ["restore", "lzmut-base"]:
            self.restores += 1
            self.canary_active = False
            self.candidate_active = False
            return {"ok": True, "output": "restored"}
        if args[:1] == ["upload"]:
            self.candidate_active = True
            return {"ok": True, "output": "uploaded"}
        if args[:1] == ["exec"]:
            last = str(args[-1]) if args else ""
            if last == "canary":
                self.canary_active = True
            elif last == "canary_cleanup":
                self.canary_active = False
            elif last == "gt":
                output = "GT lz_canary" if (self.candidate_active and self.ground_truth_seen) else "GT baseline"
                return {"ok": True, "output": output}
            elif last == "telemetry":
                output = "ProcessCreate lz_canary_exec" if self.candidate_active else "NO_EVENTS"
                return {"ok": True, "output": output}
            elif last == "health":
                return {"ok": True, "output": self.health_output}
            return {"ok": True, "output": "ok"}
        return {"ok": True, "output": "ok"}


def _oracle_profile(**overrides):
    profile = SimpleNamespace(
        name="defender",
        platform="windows",
        version="1.0",
        policy="defender-default",
        cloud_connectivity="hybrid",
        verify_cmd="sc query WinDefend",
        detect_cmd="",
        detect_patterns=(),
        block_patterns=(),
        telemetry_cmd="",
        telemetry_patterns=(),
        telemetry_health_cmd="health",
        telemetry_health_patterns=("TELEMETRY_READY",),
        canary_cmd="canary",
        canary_patterns=(),
        canary_mode="detect",
        canary_cleanup_cmd="canary_cleanup",
        ground_truth_cmd="",
        ground_truth_patterns=(),
        matrix={},
    )
    for key, value in overrides.items():
        setattr(profile, key, value)
    return profile


def _configure_oracle(tmp_path, monkeypatch, winbox, profile, **kwargs):
    oracle = LabOracle(
        target="192.168.56.10",
        sessions_dir=tmp_path / "sessions",
        payload={"rhost": "192.168.56.10"},
        edr_name="defender",
        winbox_module=winbox,
        dwell_sec=0,
        **kwargs,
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
    return oracle


def test_lab_oracle_accepts_clean_candidate_and_rejects_detection(tmp_path, monkeypatch):
    winbox = FakeLabWinBox()
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, _oracle_profile())
    accepted = oracle.evaluate(_candidate(tmp_path / "ok"), log=lambda _text: None)
    assert accepted.accepted is True
    assert accepted.checkin is True
    assert accepted.canary_passed is True
    assert accepted.verdict == "clean"
    assert accepted.state == "absent"
    assert accepted.telemetry_verified is True
    assert accepted.matrix["sensor"] == "defender"
    assert accepted.matrix["version"] == "1.0"
    assert accepted.matrix["policy"] == "defender-default"
    assert accepted.matrix["cloud_connectivity"] == "hybrid"
    assert accepted.matrix["verdict"] == "clean"
    assert accepted.matrix["canary_passed"] is True
    assert winbox.restores >= 2

    winbox_bad = FakeLabWinBox(candidate_detected=True)
    oracle_bad = _configure_oracle(tmp_path, monkeypatch, winbox_bad, _oracle_profile())
    detected = oracle_bad.evaluate(_candidate(tmp_path / "bad"), log=lambda _text: None)
    assert detected.accepted is False
    assert detected.detected is True
    assert detected.state == "alerted"
    assert detected.verdict == "alerted"
    assert any("EDR detected" in reason for reason in detected.reasons)


def test_oracle_positive_control_is_mandatory(tmp_path, monkeypatch):
    winbox = FakeLabWinBox(canary_detected=False)
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, _oracle_profile())
    decision = oracle.evaluate(_candidate(tmp_path / "no_canary"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.verdict == "inconclusive"
    assert decision.canary_passed is False
    assert decision.canary["passed"] is False
    assert any("positive control" in reason for reason in decision.reasons)
    assert not winbox.candidate_active


def test_oracle_telemetry_liveness_gate_fails_closed(tmp_path, monkeypatch):
    winbox = FakeLabWinBox(health_output="NO_AUDIT")
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, _oracle_profile())
    decision = oracle.evaluate(_candidate(tmp_path / "health_bad"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.verdict == "inconclusive"
    assert any("telemetry liveness" in reason for reason in decision.reasons)


def test_oracle_detection_evidence_missing_fails_closed(tmp_path, monkeypatch):
    winbox = FakeLabWinBox(candidate_unverified=True)
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, _oracle_profile())
    decision = oracle.evaluate(_candidate(tmp_path / "unverified"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.verdict == "inconclusive"
    assert decision.telemetry_verified is False
    assert any("fail-closed" in reason for reason in decision.reasons)


def test_oracle_ground_truth_miss_is_test_failed(tmp_path, monkeypatch):
    winbox = FakeLabWinBox(ground_truth_seen=False)
    profile = _oracle_profile(ground_truth_cmd="gt", ground_truth_patterns=("lz_canary",))
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, profile)
    decision = oracle.evaluate(_candidate(tmp_path / "gt_miss"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.verdict == "test_failed"
    assert decision.ground_truth["configured"] is True
    assert decision.ground_truth["observed"] is False
    assert any("ground truth" in reason for reason in decision.reasons)


def test_oracle_ground_truth_observed_and_matrix_mapping(tmp_path, monkeypatch):
    winbox = FakeLabWinBox(ground_truth_seen=True)
    profile = _oracle_profile(ground_truth_cmd="gt", ground_truth_patterns=("lz_canary",))
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, profile)
    decision = oracle.evaluate(_candidate(tmp_path / "gt_ok"), log=lambda _text: None)
    assert decision.accepted is True
    assert decision.ground_truth["observed"] is True
    mapping = decision.to_mapping()
    assert mapping["matrix"]["ground_truth_observed"] is True
    assert mapping["verdict"] == "clean"


def test_oracle_telemetry_only_is_partial_coverage_not_clean(tmp_path, monkeypatch):
    winbox = FakeLabWinBox()
    profile = _oracle_profile(telemetry_cmd="telemetry", telemetry_patterns=("ProcessCreate",))
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, profile)
    decision = oracle.evaluate(_candidate(tmp_path / "telemetry_only"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.detected is False
    assert decision.state == "telemetry_only"
    assert decision.verdict == "telemetry_only"
    assert any("telemetry observed" in reason for reason in decision.reasons)


def test_oracle_dwell_window_and_snapshot_defaults(tmp_path):
    from modules.beacon_mutation.oracle import DEFAULT_DWELL_SEC, DWELL_FLAG

    sleeps = []
    oracle = LabOracle(
        target="192.168.56.10",
        sessions_dir=tmp_path,
        payload={},
        dwell_sec=12,
        sleep=sleeps.append,
    )
    oracle._wait_dwell(lambda _text: None)
    assert sleeps == [12.0]
    assert LabOracle(target="192.168.56.10", sessions_dir=tmp_path, payload={}).dwell_sec == DEFAULT_DWELL_SEC
    assert LabOracle(target="192.168.56.10", sessions_dir=tmp_path, payload={DWELL_FLAG: 7}).dwell_sec == 7.0
    assert oracle._snapshot_enabled(SimpleNamespace(transport="winbox")) is True
    assert oracle._snapshot_enabled(SimpleNamespace(transport="docker")) is False
    opt_out = LabOracle(
        target="192.168.56.10",
        sessions_dir=tmp_path,
        payload={"loop_windows_mutation_snapshot": False},
    )
    assert opt_out._snapshot_enabled(SimpleNamespace(transport="winbox")) is False


def test_oracle_parse_detection_clean_and_alerts(tmp_path):
    oracle = LabOracle(target="192.168.56.10", sessions_dir=tmp_path, payload={})
    clean = oracle.parse_detection("No threats found")
    assert clean["detected"] is False
    assert clean["state"] == "absent"
    assert clean["telemetry_verified"] is True
    bad = oracle.parse_detection("Microsoft Defender Antivirus quarantined beacon.exe")
    assert bad["detected"] is True
    assert bad["blocked"] is True
    assert bad["state"] == "blocked"
    assert bad["alerts"]
    unverified = oracle.parse_detection("", command_ok=False)
    assert unverified["uncertain"] is True
    assert unverified["state"] == "inconclusive"
    custom = oracle.parse_detection("Threat Name: Trojan", extra_patterns=("Threat Name",))
    assert custom["detected"] is True
    assert custom["state"] == "alerted"


def test_oracle_parse_detection_distinguishes_telemetry_only_and_inconclusive(tmp_path):
    oracle = LabOracle(target="192.168.56.10", sessions_dir=tmp_path, payload={})
    telemetry = oracle.parse_detection(
        "NO_ALERTS",
        telemetry_output="ProcessCreate lz_canary_exec",
        telemetry_patterns=("ProcessCreate",),
    )
    assert telemetry["detected"] is False
    assert telemetry["telemetry_only"] is True
    assert telemetry["state"] == "telemetry_only"
    assert telemetry["telemetry_verified"] is True
    assert telemetry["telemetry_lines"]
    unavailable = oracle.parse_detection(
        "NO_AUDIT",
        telemetry_output="",
        telemetry_command_ok=False,
    )
    assert unavailable["state"] == "inconclusive"
    assert unavailable["telemetry_verified"] is False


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
                verdict="clean",
                state="absent",
                telemetry_verified=True,
                canary_passed=True,
                matrix={
                    "sensor": "defender",
                    "version": "1.0",
                    "policy": "defender-default",
                    "cloud_connectivity": "hybrid",
                    "state": "absent",
                    "verdict": "clean",
                },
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
    assert row["decision"]["matrix"]["sensor"] == "defender"
    mapping = report.to_mapping()
    assert mapping["matrix"][0]["sensor"] == "defender"
    assert mapping["matrix"][0]["accepted"] is True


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
    shown: list[tuple[str, str, str]] = []
    ok = service.run_windows_mutation_fallback(
        {"loop_windows_mutation_fallback": True, "rhost": "192.168.122.59"},
        logs.append,
        tmp_path,
        "192.168.122.59",
        client_id="lzfb_exact_id",
        store=SimpleNamespace(latest_profile=lambda: profile),
        builder=Builder(),
        code_log=lambda language, code, title: shown.append((language, code, title)),
    )
    assert ok is True
    assert captured["recipe"].params["client_id_suffix"] == ""
    assert captured["payload"]["beacon_client_id"] == "lzfb_exact_id"
    assert any("deploying promoted profile" in line for line in logs)
    assert shown and shown[0][0] == "yaml"
    assert "profile_recipe" in shown[0][1]


def test_matrix_rows_collect_sensor_configuration_dimensions(tmp_path):
    from cli.commands.beacon_mutation import matrix_rows

    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    store.reports_dir.mkdir(parents=True, exist_ok=True)
    report = store.reports_dir / "run_matrix.jsonl"
    row = {
        "candidate_id": "cand_01",
        "recipe_id": "windows_lab_baseline",
        "decision": {
            "accepted": False,
            "reasons": ["EDR telemetry observed the candidate without an alert"],
            "matrix": {
                "technique": "beacon_mutate",
                "sensor": "sysmon",
                "version": "1.0",
                "policy": "sysmon-default",
                "cloud_connectivity": "local",
                "state": "telemetry_only",
                "verdict": "telemetry_only",
                "canary_passed": True,
                "ground_truth_observed": True,
            },
        },
    }
    report.write_text(json.dumps(row) + "\n", encoding="utf-8")
    rows = matrix_rows(store, "run_matrix")
    assert len(rows) == 1
    assert rows[0]["sensor"] == "sysmon"
    assert rows[0]["version"] == "1.0"
    assert rows[0]["policy"] == "sysmon-default"
    assert rows[0]["cloud_connectivity"] == "local"
    assert rows[0]["state"] == "telemetry_only"
    assert rows[0]["run_id"] == "run_matrix"
    assert matrix_rows(store, "missing") == []


def test_oracle_matrix_row_records_configuration_scope_and_promotion_fields(tmp_path, monkeypatch):
    from modules.beacon_mutation.matrix import promotable_row, promotion_gaps

    winbox = FakeLabWinBox()
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, _oracle_profile())
    decision = oracle.evaluate(_candidate(tmp_path / "schema"), log=lambda _text: None)
    matrix = decision.matrix
    assert matrix["measurement_class"] == "oracle_measured"
    assert matrix["oracle_scope"] == "lab_only"
    assert matrix["runtime"] == "winbox"
    assert matrix["detection_surface"] == "unknown"
    assert matrix["telemetry_recorded"] is True
    assert matrix["checkin_passed"] is True
    assert matrix["beacon_loop_ok"] is True
    assert matrix["beacon_loop_verdict"] == "success"
    assert matrix["ground_truth_configured"] is False
    assert matrix["measured_at"]
    assert "dwell_sec" in matrix
    assert promotion_gaps(matrix) == []
    assert promotable_row(matrix) is True


def test_inconclusive_oracle_row_is_never_promotable(tmp_path, monkeypatch):
    from modules.beacon_mutation.matrix import promotable_row, promotion_gaps

    winbox = FakeLabWinBox(canary_detected=False)
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, _oracle_profile())
    decision = oracle.evaluate(_candidate(tmp_path / "inconclusive"), log=lambda _text: None)
    assert decision.verdict == "inconclusive"
    assert "canary_passed" in promotion_gaps(decision.matrix)
    assert promotable_row(decision.matrix) is False


def test_oracle_rejects_profile_with_unresolved_tenant_placeholders(tmp_path, monkeypatch):
    from modules.edr_catalog import EdrProfile

    profile = EdrProfile(
        name="falcon",
        description="trial",
        platform="windows",
        agent_url="https://your-tenant.example/agent.msi",
        agent_installer="falcon.msi",
        install_cmd="msiexec /i falcon.msi CID=<paste-your-trial-CID>",
        service="CSFalconService",
        verify_cmd="sc query CSFalconService",
        uninstall_cmd="msiexec /x falcon.msi",
        telemetry_cmd="query",
        telemetry_patterns=("event",),
        telemetry_health_cmd="health",
        telemetry_health_patterns=("RUNNING",),
        canary_patterns=("EICAR",),
    )
    oracle = _configure_oracle(tmp_path, monkeypatch, FakeLabWinBox(), profile)
    decision = oracle.evaluate(_candidate(tmp_path / "placeholder"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.verdict == "inconclusive"
    assert any("placeholder" in reason for reason in decision.reasons)
    assert decision.matrix["verdict"] == "inconclusive"


def _schema_matrix(**overrides):
    row = {
        "technique": "beacon_mutate",
        "sensor": "defender",
        "platform": "windows",
        "version": "1.0",
        "policy": "defender-default",
        "cloud_connectivity": "saas",
        "runtime": "winbox",
        "measured_at": "2026-12-20T10:00:00+00:00",
        "measurement_class": "oracle_measured",
        "oracle_scope": "lab_only",
        "state": "absent",
        "verdict": "clean",
        "accepted": True,
        "detected": False,
        "blocked": False,
        "telemetry_verified": True,
        "telemetry_recorded": True,
        "canary_passed": True,
        "ground_truth_configured": False,
        "ground_truth_observed": False,
        "checkin_passed": True,
        "beacon_loop_ok": True,
        "beacon_loop_verdict": "success",
        "detection_surface": "unknown",
        "dwell_sec": 20.0,
    }
    row.update(overrides)
    return row


def test_matrix_collection_summary_and_markdown_promotion(tmp_path):
    from modules.beacon_mutation.matrix import (
        collect_matrix_rows,
        filter_promotable,
        promotable_row,
        promotion_gaps,
        render_markdown,
        summarize_rows,
    )

    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    record_one = {
        "candidate_id": "cand_01",
        "attempt_index": 1,
        "recipe_id": "windows_lab_baseline",
        "decision": {
            "accepted": False,
            "reasons": ["EDR detected the candidate (alerted)"],
            "matrix": _schema_matrix(
                state="alerted",
                verdict="alerted",
                detected=True,
                measured_at="2026-12-20T10:00:00+00:00",
                checkin_passed=True,
                beacon_loop_ok=False,
            ),
        },
    }
    record_two = {
        "candidate_id": "cand_02",
        "attempt_index": 2,
        "recipe_id": "windows_lab_baseline",
        "decision": {
            "accepted": True,
            "reasons": [],
            "matrix": _schema_matrix(measured_at="2026-12-20T10:00:30+00:00"),
        },
    }
    legacy = {
        "candidate_id": "cand_03",
        "recipe_id": "legacy",
        "decision": {
            "accepted": False,
            "reasons": [],
            "matrix": {"sensor": "legacy", "state": "absent", "verdict": "clean"},
        },
    }
    malformed = {"candidate_id": "bad", "decision": {"matrix": "not-a-mapping"}}
    (reports_dir / "run_one.jsonl").write_text(
        "\n".join(json.dumps(record) for record in (record_one, record_two, legacy, malformed)) + "\n",
        encoding="utf-8",
    )
    rows = collect_matrix_rows(reports_dir, "run_one")
    assert [row["candidate_id"] for row in rows] == ["cand_01", "cand_02", "cand_03"]
    assert rows[0]["attempt_index"] == 1
    assert rows[1]["run_id"] == "run_one"
    assert rows[2]["measurement_class"] == "catalogue"
    assert promotable_row(rows[2]) is False
    assert "measurement_class" in promotion_gaps(rows[2])

    published = filter_promotable(rows)
    assert [row["candidate_id"] for row in published] == ["cand_01", "cand_02"]
    summary = summarize_rows(published)
    assert len(summary) == 1
    assert summary[0]["attempts"] == 2
    assert summary[0]["accepted"] is True
    assert summary[0]["candidate_id"] == "cand_02"
    assert summary[0]["time_to_evasion_s"] == 30.0

    table = render_markdown(rows)
    assert "| technique | sensor |" in table
    assert "cand_03" not in table
    assert "2026-12-20T10:00:30+00:00" in table


def test_promotion_gate_requires_clean_evidence_and_configuration():
    from modules.beacon_mutation.matrix import promotable_row, promotion_gaps

    assert promotable_row(_schema_matrix()) is True
    assert "checkin_passed" in promotion_gaps(_schema_matrix(checkin_passed=False))
    assert "beacon_loop_ok" in promotion_gaps(_schema_matrix(beacon_loop_ok=False))
    assert "ground_truth_observed" in promotion_gaps(
        _schema_matrix(ground_truth_configured=True, ground_truth_observed=False)
    )
    assert "runtime" in promotion_gaps(_schema_matrix(runtime="unknown"))
    assert "measurement_class" in promotion_gaps(_schema_matrix(measurement_class="catalogue"))


def test_cli_matrix_flags_emit_scope_summary_and_promotable_markdown(tmp_path, capsys):
    from cli.commands.beacon_mutation import BeaconMutationCommandSet

    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    store.reports_dir.mkdir(parents=True, exist_ok=True)
    records = [
        {
            "candidate_id": "cand_01",
            "attempt_index": 1,
            "recipe_id": "r",
            "decision": {
                "accepted": False,
                "reasons": [],
                "matrix": _schema_matrix(
                    state="alerted",
                    verdict="alerted",
                    detected=True,
                    checkin_passed=True,
                    beacon_loop_ok=False,
                    measured_at="2026-12-20T10:00:00+00:00",
                ),
            },
        },
        {
            "candidate_id": "cand_02",
            "attempt_index": 2,
            "recipe_id": "r",
            "decision": {
                "accepted": True,
                "reasons": [],
                "matrix": _schema_matrix(
                    measured_at="2026-12-20T10:00:30+00:00",
                ),
            },
        },
        {
            "candidate_id": "cand_03",
            "recipe_id": "legacy",
            "decision": {"accepted": False, "reasons": [], "matrix": {"sensor": "legacy"}},
        },
    ]
    (store.reports_dir / "run_cli.jsonl").write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )
    command = BeaconMutationCommandSet()
    command._matrix(store, ["run_cli", "--summary"])
    summary_out = capsys.readouterr().out
    assert '"attempts": 2' in summary_out
    assert '"time_to_evasion_s": 30.0' in summary_out
    assert '"oracle_scope": "lab_only"' in summary_out
    assert "technique_invariant_detections" in summary_out

    command._matrix(store, ["run_cli", "--markdown", "--published"])
    markdown_out = capsys.readouterr().out
    assert "| technique | sensor |" in markdown_out
    assert "legacy" not in markdown_out
    assert "cand_03" not in markdown_out
    assert "lab-only measurement log" in markdown_out
    assert "technique_invariant_detections" in markdown_out

    command._matrix(store, ["run_cli", "--published"])
    published_out = capsys.readouterr().out
    assert "cand_01" in published_out
    assert "cand_02" in published_out
    assert "legacy" not in published_out


def test_oracle_records_declared_detection_surface_or_unknown(tmp_path, monkeypatch):
    winbox = FakeLabWinBox()
    profile = _oracle_profile(matrix={"detection_surface": "process_behavior"})
    oracle = _configure_oracle(tmp_path, monkeypatch, winbox, profile)
    decision = oracle.evaluate(_candidate(tmp_path / "surface"), log=lambda _text: None)
    assert decision.matrix["detection_surface"] == "process_behavior"

    profile_bad = _oracle_profile(matrix={"detection_surface": "made_up"})
    oracle_bad = _configure_oracle(tmp_path, monkeypatch, FakeLabWinBox(), profile_bad)
    decision_bad = oracle_bad.evaluate(_candidate(tmp_path / "surface_bad"), log=lambda _text: None)
    assert decision_bad.matrix["detection_surface"] == "unknown"


def test_linux_recipe_target_params_and_randomization():
    recipe = _recipe(
        id="bsb_recipe",
        target="blackwraith",
        params={
            "compile_on_victim": True,
            "self_delete": False,
            "anti_debug": False,
            "wipe_env": False,
            "seal_state": True,
            "masq": "[kworker/0:1]",
            "binary_name": "beacon",
            "sleep_base_ms": 7000,
            "min_jitter_pct": 10,
            "max_jitter_pct": 30,
        },
    )
    assert recipe.target == "blacksandbeacon"
    assert recipe.params["masq"] == "[kworker/0:1]"
    assert recipe.params["compile_on_victim"] is True
    rendered = render_recipe(recipe, seed="deadbeef")
    assert "xor_key_hex" not in rendered.params
    assert rendered.env == {}
    assert rendered.params["client_id_suffix"] == rendered.nonce[:6]
    with pytest.raises(RecipeValidationError):
        _recipe(target="plan9")
    with pytest.raises(RecipeValidationError):
        _recipe(target="blacksandbeacon", params={"binary_name": "../evil"})
    with pytest.raises(RecipeValidationError):
        _recipe(target="blacksandbeacon", params={"masq": ""})


def _fake_bsb_source(root: Path) -> Path:
    live = root / "external" / ".exploit" / "blacksandbeacon"
    for directory in ("include", "beacons/v4", "bof", "config"):
        (live / directory).mkdir(parents=True, exist_ok=True)
    (live / "Makefile").write_text(
        "beacon-bw:\n\tmkdir -p build\n\tprintf '\\177ELF' > build/beacon-bw\n",
        encoding="utf-8",
    )
    (live / "beacons" / "v4" / "beacon.c").write_text(
        '#define BSB_BUILD_NONCE "0000000000000000"\nint main(void){return 0;}\n',
        encoding="utf-8",
    )
    (live / "include" / "bw_pipeline.c").write_text("/* pipeline */\n", encoding="utf-8")
    (live / "include" / "config.c").write_text("/* config */\n", encoding="utf-8")
    (live / "bof" / "keep.txt").write_text("bof", encoding="utf-8")
    (live / "config" / "config.example.json").write_text("{}", encoding="utf-8")
    return live


def test_linux_sandbox_builds_with_config_and_keeps_live_tree(tmp_path):
    live_root = tmp_path / "repo"
    live = _fake_bsb_source(live_root)
    live_sessions = tmp_path / "sessions"
    live_sessions.mkdir()
    (live_sessions / "key.aes").write_text("ab" * 32, encoding="utf-8")
    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    builder = SandboxBuilder(live_root=live_root, store=store, build_timeout_s=30)
    recipe = _recipe(
        id="bsb_build",
        target="blacksandbeacon",
        params={
            "binary_name": "beacon",
            "compile_on_victim": True,
            "seal_state": True,
            "masq": "[kworker/0:1]",
            "sleep_base_ms": 8000,
            "max_jitter_pct": 25,
        },
    )
    payload = {
        "c2_bind_address": "127.0.0.1",
        "c2_port": 4444,
        "http_port": 8080,
        "beacon_http_transport": True,
        "beacon_client_id": "bsb_x",
    }
    original = (live / "beacons" / "v4" / "beacon.c").read_text(encoding="utf-8")
    candidate = builder.prepare(recipe, payload, live_sessions, "run_linux", "cand01", seed="deadbeef")
    assert candidate.platform == "linux"
    assert candidate.target == "blacksandbeacon"
    assert candidate.beacon_path.is_file()
    assert candidate.beacon_path.read_bytes().startswith(b"\x7fELF")
    assert candidate.config_path is not None and candidate.config_path.is_file()
    assert candidate.stub_path is None and candidate.encrypted_path is None
    assert set(candidate.hashes()) == {"beacon", "config.json"}
    assert candidate.build_metadata["make"]
    assert "TOOLS" not in candidate.build_metadata["build_flags"] or candidate.build_metadata["toolchain"] == ""
    assert "AA_LAB_CFLAGS" not in candidate.build_metadata["build_flags"]
    config = json.loads(candidate.config_path.read_text(encoding="utf-8"))
    assert config["c2"]["client_id"] == candidate.client_id
    assert config["c2"]["url"] == "http://127.0.0.1:8080"
    assert config["stealth"] == {
        "masq": "[kworker/0:1]",
        "self_delete": False,
        "anti_debug": False,
        "wipe_env": False,
        "seal_state": True,
        "compile_in_memory": True,
    }
    assert config["timing"]["sleep_seconds"] == 8
    assert config["timing"]["jitter_percent"] == 25
    assert (live / "beacons" / "v4" / "beacon.c").read_text(encoding="utf-8") == original
    patched = (candidate.source_dir / "beacons" / "v4" / "beacon.c").read_text(encoding="utf-8")
    assert candidate.nonce in patched
    from modules.beacon_kinds import kind_for

    assert kind_for(candidate.client_id, live_sessions) == "bsb"


def _linux_candidate(tmp_path: Path) -> CandidateArtifacts:
    candidate = _candidate(tmp_path)
    candidate.beacon_path.write_bytes(b"\x7fELF" + b"\x00" * 64)
    if candidate.config_path is not None:
        candidate.config_path.write_text(
            json.dumps({"c2": {"client_id": candidate.client_id}, "crypto": {"mode": "cfb"}}),
            encoding="utf-8",
        )
    return replace(
        candidate,
        stub_path=None,
        encrypted_path=None,
        output_name="beacon",
        platform="linux",
        target="blacksandbeacon",
    )


class FakeLinuxGuest:
    def __init__(
        self,
        *,
        health_ok: bool = True,
        canary_detected: bool = True,
        candidate_detected: bool = False,
        candidate_alert: bool = False,
    ):
        self.health_ok = health_ok
        self.canary_detected = canary_detected
        self.candidate_detected = candidate_detected
        self.candidate_alert = candidate_alert
        self.canary_active = False
        self.candidate_active = False
        self.uploaded: list[tuple[str, str]] = []
        self.commands: list[str] = []

    def exec(self, machine, command, timeout_s=120, payload=None, *args, **kwargs):
        self.commands.append(command)
        if command.startswith("mkdir -p"):
            return True, ""
        if "printf" in command and "lz_canary" in command:
            self.canary_active = True
            return True, ""
        if command == "canary_cleanup" or command.startswith("rm -f /tmp/lz_canary"):
            self.canary_active = False
            return True, ""
        if command == "detect":
            if self.canary_active and self.canary_detected:
                return True, "Notice lz_canary_exec"
            if self.candidate_active and self.candidate_alert:
                return True, "Notice blacksand"
            return True, "NO_ALERTS"
        if command == "telemetry":
            if self.canary_active and self.canary_detected:
                return True, "event processName lz_canary_exec"
            if self.candidate_active and self.candidate_detected:
                return True, "event processName blacksand"
            return True, "NO_ALERTS"
        if command == "health":
            return (True, "FALCO_READY") if self.health_ok else (True, "NO_FALCO")
        if command == "verify":
            return True, "RUNNING"
        if "nohup env BSB_CONFIG=" in command:
            self.candidate_active = True
            return True, "123"
        if "rm -rf /tmp/lzmut_" in command:
            self.candidate_active = False
            return True, ""
        return True, "ok"

    def upload(self, machine, local, guest_path, payload=None, *args, **kwargs):
        self.uploaded.append((str(local), guest_path))
        return True, "uploaded"


def _linux_profile(**overrides):
    profile = SimpleNamespace(
        name="falco-linux",
        platform="linux",
        version="0.38",
        policy="falco-default-rules",
        cloud_connectivity="local",
        verify_cmd="verify",
        detect_cmd="detect",
        detect_patterns=("Notice",),
        block_patterns=(),
        telemetry_cmd="telemetry",
        telemetry_patterns=("lz_canary|blacksand|Notice",),
        telemetry_health_cmd="health",
        telemetry_health_patterns=("FALCO_READY",),
        canary_cmd="",
        canary_patterns=("lz_canary",),
        canary_mode="telemetry",
        canary_cleanup_cmd="canary_cleanup",
        ground_truth_cmd="",
        ground_truth_patterns=(),
        matrix={"sensor_tier": "runtime-ebpf"},
    )
    for key, value in overrides.items():
        setattr(profile, key, value)
    return profile


def _configure_linux_oracle(tmp_path, monkeypatch, guest, profile):
    from modules import edr_targets

    machine = SimpleNamespace(
        id="lab-docker",
        name="lab-docker",
        ip="172.17.0.2",
        transport="docker",
        platform="linux",
        to_mapping=lambda: {"id": "lab-docker", "transport": "docker", "platform": "linux"},
    )
    oracle = LabOracle(
        target="172.17.0.2",
        sessions_dir=tmp_path / "sessions",
        payload={"rhost": "172.17.0.2"},
        edr_name=profile.name,
        machine=machine,
        dwell_sec=0,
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
            "commands_queued": ["id"],
            "notes": [],
        },
    )
    monkeypatch.setattr(edr_targets, "guest_exec", guest.exec)
    monkeypatch.setattr(edr_targets, "guest_upload", guest.upload)
    return oracle


def test_linux_oracle_accepts_clean_candidate_and_promotes_linux_row(tmp_path, monkeypatch):
    from modules.beacon_mutation.matrix import promotable_row

    guest = FakeLinuxGuest()
    oracle = _configure_linux_oracle(tmp_path, monkeypatch, guest, _linux_profile())
    decision = oracle.evaluate(_linux_candidate(tmp_path / "linux_ok"), log=lambda _text: None)
    assert decision.accepted is True
    assert decision.verdict == "clean"
    assert decision.state == "absent"
    assert decision.canary_passed is True
    assert decision.telemetry_verified is True
    assert decision.matrix["platform"] == "linux"
    assert decision.matrix["runtime"] == "docker"
    assert decision.matrix["sensor"] == "falco-linux"
    assert decision.matrix["checkin_passed"] is True
    assert decision.matrix["beacon_loop_ok"] is True
    assert promotable_row(decision.matrix) is True
    assert guest.canary_active is False
    assert guest.candidate_active is False
    uploaded_paths = [path for _local, path in guest.uploaded]
    assert any(path.endswith("/beacon") for path in uploaded_paths)
    assert any(path.endswith("/config.json") for path in uploaded_paths)
    launch = next(command for command in guest.commands if "nohup env BSB_CONFIG=" in command)
    assert "/tmp/lzmut_lazyown_auto_x" in launch
    assert any("rm -rf /tmp/lzmut_lazyown_auto_x" in command for command in guest.commands)


def test_linux_oracle_health_failure_is_inconclusive_and_never_launches(tmp_path, monkeypatch):
    guest = FakeLinuxGuest(health_ok=False)
    oracle = _configure_linux_oracle(tmp_path, monkeypatch, guest, _linux_profile())
    decision = oracle.evaluate(_linux_candidate(tmp_path / "linux_health"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.verdict == "inconclusive"
    assert decision.state == "inconclusive"
    assert any("telemetry liveness" in reason for reason in decision.reasons)
    assert guest.candidate_active is False
    assert guest.uploaded == []


def test_linux_oracle_silent_canary_is_inconclusive_and_never_launches(tmp_path, monkeypatch):
    guest = FakeLinuxGuest(canary_detected=False)
    oracle = _configure_linux_oracle(tmp_path, monkeypatch, guest, _linux_profile())
    decision = oracle.evaluate(_linux_candidate(tmp_path / "linux_canary"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.verdict == "inconclusive"
    assert decision.canary_passed is False
    assert any("positive control" in reason for reason in decision.reasons)
    assert guest.candidate_active is False
    assert guest.uploaded == []


def test_linux_oracle_telemetry_only_is_not_promoted(tmp_path, monkeypatch):
    from modules.beacon_mutation.matrix import promotable_row

    guest = FakeLinuxGuest(candidate_detected=True)
    oracle = _configure_linux_oracle(tmp_path, monkeypatch, guest, _linux_profile())
    decision = oracle.evaluate(_linux_candidate(tmp_path / "linux_telemetry"), log=lambda _text: None)
    assert decision.accepted is False
    assert decision.state == "telemetry_only"
    assert decision.verdict == "telemetry_only"
    assert any("telemetry observed" in reason for reason in decision.reasons)
    assert promotable_row(decision.matrix) is False or decision.matrix["verdict"] == "telemetry_only"


def test_mutation_engine_selects_linux_recipe_and_passes_platform_hint(tmp_path, monkeypatch):
    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    store.seeds_dir.mkdir(parents=True)
    from modules.beacon_mutation.recipes import save_recipe

    save_recipe(
        _recipe(
            id="linux_seed",
            target="blacksandbeacon",
            params={"compile_on_victim": True, "binary_name": "beacon"},
        ),
        store.seeds_dir / "linux_seed.yaml",
    )
    save_recipe(_recipe(id="windows_seed"), store.seeds_dir / "windows_seed.yaml")
    captured = {}

    class FakeBuilder:
        def prepare(self, recipe, payload, sessions_dir, run_id, candidate_id, seed=None):
            captured["recipe"] = recipe
            captured["payload"] = dict(payload)
            return _candidate(tmp_path / f"{run_id}_{candidate_id}")

    class FakeOracle:
        def evaluate(self, candidate, log, baseline=None):
            return OracleDecision(accepted=False, reasons=("test",))

    def factory(**kwargs):
        captured["oracle_payload"] = dict(kwargs["payload"])
        return FakeOracle()

    monkeypatch.setattr("modules.beacon_mutation.service.SandboxBuilder", lambda store=None: FakeBuilder())
    engine = MutationEngine(
        store=store,
        builder=FakeBuilder(),
        oracle_factory=factory,
        log=lambda _text: None,
        max_candidates=1,
    )
    report = engine.run(
        target="172.17.0.2",
        payload={"rhost": "172.17.0.2"},
        sessions_dir=tmp_path / "sessions",
        edr_name="falco-linux",
    )
    assert report.candidates and report.candidates[0]["recipe_id"] == "linux_seed"
    assert captured["recipe"].target == "blacksandbeacon"
    assert captured["oracle_payload"]["_edr_platform"] == "linux"
