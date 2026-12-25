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


def test_matrix_row_preserves_v2_lineage_fields() -> None:
    """Given a report record with lineage, When normalized, Then every v2 field is preserved."""
    from modules.beacon_mutation.longevity import lineage_fields, longevity_summary, sensor_signature
    from modules.beacon_mutation.matrix import matrix_row_from_record

    matrix = {
        "technique": "beacon_mutate",
        "sensor": "defender",
        "platform": "windows",
        "version": "1.0",
        "policy": "default",
        "cloud_connectivity": "saas",
        "runtime": "winbox",
        "measured_at": "2026-12-20T10:00:00+00:00",
        "verdict": "clean",
        "state": "absent",
        "accepted": True,
    }
    record = {
        "candidate_id": "cand_01",
        "attempt_index": 1,
        "recipe_id": "recipe_a",
        "seed": "deadbeef",
        "change_surfaces": ["artifact_static"],
        "build_metadata": {"toolchain": "mingw"},
        "recipe_fingerprint": "abc123",
        "observation_id": "obs_1",
        "parent_observation_id": "obs_0",
        "knobs": ["params.sleep_base_ms"],
        "decision": {"accepted": True, "reasons": [], "matrix": matrix},
    }
    row = matrix_row_from_record(record, "run_1")
    assert row is not None
    assert row["seed"] == "deadbeef"
    assert row["change_surfaces"] == ["artifact_static"]
    assert row["build_metadata"] == {"toolchain": "mingw"}
    assert row["recipe_fingerprint"] == "abc123"
    assert row["series_id"]
    assert row["observation_id"] == "obs_1"
    assert row["parent_observation_id"] == "obs_0"
    assert row["knobs"] == ["params.sleep_base_ms"]
    assert row["sensor_signature"] == sensor_signature(row)

    derived = lineage_fields({**record, "decision": {**record["decision"], "matrix": row}})
    assert derived["recipe_fingerprint"] == "abc123"
    assert derived["series_id"] == row["series_id"]
    summary = longevity_summary([row])
    assert summary["observations"] == 1
    assert summary["clusters"][0]["series_id"] == row["series_id"]


def test_longevity_clusters_group_same_series_and_keep_parent_links() -> None:
    """Given two observations of the same recipe/sensor, When clustered, Then they share a series."""
    from modules.beacon_mutation.longevity import longevity_summary
    from modules.beacon_mutation.matrix import matrix_row_from_record

    def _record(candidate: str, measured: str, parent: str = "") -> dict:
        matrix = _schema_matrix(measured_at=measured)
        return {
            "candidate_id": candidate,
            "attempt_index": int(candidate.split("_")[1]),
            "recipe_id": "windows_lab_baseline",
            "seed": "deadbeef",
            "change_surfaces": ["artifact_static"],
            "build_metadata": {"toolchain": "mingw"},
            "observation_id": f"obs_{candidate}",
            "parent_observation_id": parent,
            "knobs": ["params.sleep_base_ms"],
            "decision": {"accepted": True, "reasons": [], "matrix": matrix},
        }

    first = matrix_row_from_record(_record("cand_01", "2026-12-20T10:00:00+00:00"), "run_a")
    second = matrix_row_from_record(_record("cand_02", "2026-12-20T10:05:00+00:00", parent="obs_cand_01"), "run_b")
    assert first is not None and second is not None
    assert second["parent_observation_id"] == "obs_cand_01"
    assert first["series_id"] == second["series_id"]
    summary = longevity_summary([first, second])
    assert summary["series"] == 1
    assert summary["repeated_series"] == 1
    cluster = summary["clusters"][0]
    assert cluster["observations"] == 2
    assert cluster["candidate_ids"] == ["cand_01", "cand_02"]


def test_beta_priors_key_by_sensor_recipe_and_knob() -> None:
    """Given historical rows, When folded, Then Beta priors and prompt hints reflect them."""
    from modules.beacon_mutation.priors import build_priors, knob_prior, prompt_hint, recipe_prior
    from modules.beacon_mutation.matrix import matrix_row_from_record

    rows = []
    for index, accepted in enumerate((True, True, False), start=1):
        matrix = _schema_matrix(accepted=accepted, verdict="clean" if accepted else "alerted")
        record = {
            "candidate_id": f"cand_0{index}",
            "attempt_index": index,
            "recipe_id": "windows_lab_baseline",
            "seed": "deadbeef",
            "change_surfaces": ["artifact_static"],
            "knobs": ["params.sleep_base_ms"],
            "decision": {"accepted": accepted, "reasons": [], "matrix": matrix},
        }
        row = matrix_row_from_record(record, "run_1")
        assert row is not None
        rows.append(row)
    sensor = rows[0]["sensor_signature"]
    priors = build_priors(rows)
    prior = recipe_prior(priors, sensor, "windows_lab_baseline")
    assert prior is not None
    assert prior["observations"] == 3
    assert prior["successes"] == 2
    assert prior["failures"] == 1
    knob = knob_prior(priors, sensor, "artifact_static", "params.sleep_base_ms")
    assert knob is not None and knob["observations"] == 3
    hint = prompt_hint(rows, sensor=sensor)
    assert "windows_lab_baseline" in hint
    assert "params.sleep_base_ms" in hint


def test_llm_proposal_prompt_includes_observed_priors(tmp_path: Path) -> None:
    """Given stored mutation rows, When the LLM proposes, Then its prompt carries Beta priors."""
    from modules.beacon_mutation.matrix import matrix_row_from_record

    store = RecipeStore(root=tmp_path / "state", seeds_dir=tmp_path / "seeds")
    store.seeds_dir.mkdir(parents=True)
    prior_record = {
        "candidate_id": "cand_01",
        "attempt_index": 1,
        "recipe_id": "seed_recipe",
        "seed": "deadbeef",
        "change_surfaces": ["artifact_static"],
        "knobs": ["params.binary_name"],
        "decision": {
            "accepted": False,
            "reasons": ["detected"],
            "matrix": _schema_matrix(accepted=False, verdict="alerted"),
        },
    }
    store.append_report("old_run", prior_record)
    prior_row = matrix_row_from_record(prior_record, "old_run")
    assert prior_row is not None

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

    engine = MutationEngine(store=store, llm_complete=llm)
    proposal = engine._llm_proposal(
        _recipe(),
        OracleDecision(accepted=False, reasons=("detected",), matrix=prior_row),
        2,
        surface="artifact_static",
    )
    assert proposal is not None
    assert prompts and "Observed recipe priors" in prompts[0]
    assert "seed_recipe" in prompts[0]
