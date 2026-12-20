"""Instrumentation contracts for mutation surfaces, LLM retry and metadata."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from modules.beacon_mutation.matrix import SURFACE_UNKNOWN
from modules.beacon_mutation.oracle import OracleDecision
from modules.beacon_mutation.recipes import (
    ALLOWED_ENV_KEYS,
    ALLOWED_PARAM_KEYS,
    ANTI_ANALYSIS_KEYS,
    SCHEMA_ID,
    RecipeStore,
    save_recipe,
    validate_recipe,
)
from modules.beacon_mutation.sandbox import CandidateArtifacts
from modules.beacon_mutation.service import MutationEngine
from modules.beacon_mutation.surfaces import (
    ANTI_ANALYSIS_SURFACES,
    ENV_SURFACES,
    PARAM_SURFACES,
    recipe_affects_surface,
    recipe_change_surfaces,
)


def _recipe(**overrides):
    data = {
        "schema": SCHEMA_ID,
        "id": "seed_recipe",
        "description": "seed",
        "target": "blacksandbeacon",
        "params": {"binary_name": "beacon", "sleep_base_ms": 7000},
    }
    data.update(overrides)
    return validate_recipe(data)


def _artifact(tmp_path: Path, recipe_id: str = "seed_recipe") -> CandidateArtifacts:
    workspace = tmp_path / "work"
    artifacts = workspace / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    beacon = artifacts / "beacon"
    beacon.write_bytes(b"\x7fELF" + b"\x00" * 16)
    config = artifacts / "config.json"
    config.write_text(json.dumps({"c2": {"client_id": "lzmut"}}), encoding="utf-8")
    return CandidateArtifacts(
        candidate_id="cand_01",
        recipe_id=recipe_id,
        seed="deadbeef",
        nonce="0123456789abcdef",
        workspace=workspace,
        source_dir=workspace,
        artifacts_dir=artifacts,
        beacon_path=beacon,
        stub_path=None,
        encrypted_path=None,
        config_path=config,
        client_id="lzmut",
        output_name="beacon",
        source_hashes={},
        platform="linux",
        target="blacksandbeacon",
    )


def test_every_recipe_knob_declares_a_detection_surface() -> None:
    assert set(PARAM_SURFACES) == set(ALLOWED_PARAM_KEYS)
    assert set(ANTI_ANALYSIS_SURFACES) == set(ANTI_ANALYSIS_KEYS)
    assert set(ENV_SURFACES) == set(ALLOWED_ENV_KEYS)
    assert all(surfaces for surfaces in PARAM_SURFACES.values())
    assert all(surfaces for surfaces in ANTI_ANALYSIS_SURFACES.values())
    assert all(surfaces for surfaces in ENV_SURFACES.values())


def test_recipe_surface_taxonomy_distinguishes_artifact_and_behavior() -> None:
    artifact_only = _recipe(params={"binary_name": "renamed"})
    network_only = _recipe(params={"user_agent": "UA"})
    behavior = _recipe(params={"masq": "[kworker/0:1]", "compile_on_victim": True})
    assert recipe_change_surfaces(artifact_only) == frozenset({"artifact_static"})
    assert recipe_change_surfaces(network_only) == frozenset({"network"})
    assert {"process_behavior", "memory"} <= recipe_change_surfaces(behavior)
    assert recipe_affects_surface(artifact_only, "artifact_static") is True
    assert recipe_affects_surface(artifact_only, "process_behavior") is False
    assert recipe_affects_surface(artifact_only, SURFACE_UNKNOWN) is True


def test_engine_skips_llm_proposal_that_cannot_change_detected_surface(tmp_path: Path) -> None:
    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    store.seeds_dir.mkdir(parents=True)
    save_recipe(_recipe(), store.seeds_dir / "seed_recipe.yaml")
    prompts: list[str] = []

    def llm(prompt: str, _tokens: int) -> str:
        prompts.append(prompt)
        return json.dumps(
            {
                "schema": SCHEMA_ID,
                "id": "blacksandbeacon_llm_candidate_2",
                "target": "blacksandbeacon",
                "params": {"binary_name": "renamed"},
            }
        )

    class Builder:
        def prepare(self, recipe, payload, sessions_dir, run_id, candidate_id, seed=None):
            return _artifact(tmp_path, recipe.id)

    class Oracle:
        def evaluate(self, candidate, log, baseline=None):
            return OracleDecision(accepted=False, reasons=("not clean",))

    engine = MutationEngine(
        store=store,
        builder=Builder(),
        oracle_factory=lambda **_kwargs: Oracle(),
        llm_complete=llm,
        max_candidates=2,
        log=lambda _text: None,
    )
    report = engine.run(
        target="172.17.0.2",
        payload={"_edr_surface": "process_behavior"},
        sessions_dir=tmp_path / "sessions",
    )
    assert report.detection_surface == "process_behavior"
    assert len(report.candidates) == 1
    assert len(prompts) == 2
    assert "Measured detection surface is process_behavior" in prompts[0]
    assert "Previous attempt was rejected" in prompts[1]
    assert report.candidates[0]["change_surfaces"] == ["artifact_static", "process_behavior"]


def test_engine_retries_malformed_yaml_and_accepts_surface_relevant_proposal(tmp_path: Path) -> None:
    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    store.seeds_dir.mkdir(parents=True)
    save_recipe(_recipe(), store.seeds_dir / "seed_recipe.yaml")
    replies = iter(
        [
            "schema: [not valid",
            json.dumps(
                {
                    "schema": SCHEMA_ID,
                    "id": "blacksandbeacon_llm_candidate_2",
                    "target": "blacksandbeacon",
                    "params": {"masq": "[kworker/0:1]"},
                }
            ),
        ]
    )

    class Builder:
        def prepare(self, recipe, payload, sessions_dir, run_id, candidate_id, seed=None):
            return _artifact(tmp_path, recipe.id)

    class Oracle:
        def evaluate(self, candidate, log, baseline=None):
            return OracleDecision(accepted=False, reasons=("not clean",))

    engine = MutationEngine(
        store=store,
        builder=Builder(),
        oracle_factory=lambda **_kwargs: Oracle(),
        llm_complete=lambda prompt, tokens: next(replies),
        max_candidates=2,
        log=lambda _text: None,
    )
    report = engine.run(
        target="172.17.0.2",
        payload={"_edr_surface": "process_behavior"},
        sessions_dir=tmp_path / "sessions",
    )
    assert [row["recipe_id"] for row in report.candidates] == [
        "seed_recipe",
        "blacksandbeacon_llm_candidate_2",
    ]
    assert report.candidates[1]["change_surfaces"] == ["artifact_static", "process_behavior"]


def test_engine_rejects_llm_proposal_that_changes_target(tmp_path: Path) -> None:
    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    store.seeds_dir.mkdir(parents=True)
    save_recipe(_recipe(), store.seeds_dir / "seed_recipe.yaml")

    class Builder:
        def prepare(self, recipe, payload, sessions_dir, run_id, candidate_id, seed=None):
            return _artifact(tmp_path, recipe.id)

    class Oracle:
        def evaluate(self, candidate, log, baseline=None):
            return OracleDecision(accepted=False, reasons=("not clean",))

    engine = MutationEngine(
        store=store,
        builder=Builder(),
        oracle_factory=lambda **_kwargs: Oracle(),
        llm_complete=lambda prompt, tokens: json.dumps(
            {
                "schema": SCHEMA_ID,
                "id": "windows_llm_candidate_2",
                "target": "beacon",
                "params": {"masq": "[kworker/0:1]"},
            }
        ),
        max_candidates=2,
        llm_retries=0,
        log=lambda _text: None,
    )
    report = engine.run(
        target="172.17.0.2",
        payload={"_edr_surface": "process_behavior"},
        sessions_dir=tmp_path / "sessions",
    )
    assert len(report.candidates) == 1


def test_promotion_gate_never_promotes_missing_evidence_properties() -> None:
    from modules.beacon_mutation.matrix import promotable_row

    base = {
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
        "technique": "beacon_mutate",
        "sensor": "falco-linux",
        "platform": "linux",
        "version": "1.0",
        "policy": "default",
        "cloud_connectivity": "local",
        "runtime": "docker",
        "measured_at": "2026-12-20T00:00:00+00:00",
        "dwell_sec": 20.0,
    }
    assert promotable_row(base) is True
    for key, value in (
        ("telemetry_verified", False),
        ("canary_passed", False),
        ("checkin_passed", False),
        ("beacon_loop_ok", False),
        ("accepted", False),
        ("state", "alerted"),
        ("verdict", "inconclusive"),
    ):
        broken = dict(base)
        broken[key] = value
        assert promotable_row(broken) is False, key
    ground_truth_broken = dict(base, ground_truth_configured=True, ground_truth_observed=False)
    assert promotable_row(ground_truth_broken) is False
    assert pytest.approx(ground_truth_broken["dwell_sec"]) == 20.0
