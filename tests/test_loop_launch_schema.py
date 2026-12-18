"""Unified loop launch schema: parsing, rendering and web validation."""

from __future__ import annotations

import pytest

from modules.loop.launch import (
    LOOP_OPTIONS,
    SCHEMA_LAUNCH,
    default_options,
    normalize_web_options,
    options_catalog,
    parse_launch_args,
    render_option_tokens,
)


def test_schema_declares_every_launch_option_once():
    keys = [spec.key for spec in LOOP_OPTIONS]
    assert keys.count("confirm_destructive") == 2
    assert len(keys) - 1 == len(set(keys))
    defaults = default_options()
    assert defaults["skills"] == []
    assert defaults["confirm_destructive"] is None
    assert defaults["dry_run"] is False
    assert defaults["lab"] == ""
    assert defaults["experiment"] == ""
    assert set(defaults) == set(keys)


def test_parse_launch_args_covers_skills_lab_experiment_and_gates():
    parsed = parse_launch_args(
        "--target 10.0.0.5 --skills Web,PIVOT,web --gym gym_ad_lab_chain "
        "--experiment exp-2026 --dry-run --no-confirm-destructive prove the pivot"
    )
    assert parsed.options["skills"] == ["web", "pivot"]
    assert parsed.options["lab"] == "gym_ad_lab_chain"
    assert parsed.options["experiment"] == "exp-2026"
    assert parsed.options["dry_run"] is True
    assert parsed.options["confirm_destructive"] is False
    assert parsed.options["target"] == "10.0.0.5"
    assert parsed.goal == "prove the pivot"


def test_parse_launch_args_rejects_bad_skill_lab_and_experiment_shapes():
    with pytest.raises(ValueError, match="invalid skill"):
        parse_launch_args("--skills web,../evil goal")
    with pytest.raises(ValueError, match="--lab"):
        parse_launch_args("--lab bad;id goal")
    with pytest.raises(ValueError, match="--lab"):
        parse_launch_args("--lab 'two words' goal")
    with pytest.raises(ValueError, match="--experiment"):
        parse_launch_args("--experiment 'bad space' goal")


def test_render_option_tokens_roundtrip_through_parser():
    options = {
        "skills": ["web", "credentials"],
        "lab": "gym_metasploitable_ms2",
        "experiment": "nightly",
        "dry_run": True,
        "confirm_destructive": False,
    }
    tokens = render_option_tokens(options)
    reparsed = parse_launch_args(" ".join(tokens + ["goal"]))
    assert reparsed.options["skills"] == ["web", "credentials"]
    assert reparsed.options["lab"] == "gym_metasploitable_ms2"
    assert reparsed.options["experiment"] == "nightly"
    assert reparsed.options["dry_run"] is True
    assert reparsed.options["confirm_destructive"] is False
    assert reparsed.goal == "goal"
    assert render_option_tokens({"confirm_destructive": True}) == ["--confirm-destructive"]


def test_normalize_web_options_accepts_lists_strings_and_gym_alias():
    out = normalize_web_options(
        {
            "skills": ["Web", "web", "pivot"],
            "gym": "ad_lab",
            "experiment": "exp:1",
            "dry_run": "true",
            "confirm_destructive": "false",
        }
    )
    assert out == {
        "skills": ["web", "pivot"],
        "lab": "ad_lab",
        "experiment": "exp:1",
        "dry_run": True,
        "confirm_destructive": False,
    }
    assert normalize_web_options({"skills": "web, beacon"}) == {"skills": ["web", "beacon"]}
    assert normalize_web_options({}) == {}


def test_normalize_web_options_rejects_malformed_values():
    with pytest.raises(ValueError, match="skills must be"):
        normalize_web_options({"skills": 42})
    with pytest.raises(ValueError, match="invalid id"):
        normalize_web_options({"skills": ["../evil"]})
    with pytest.raises(ValueError, match="lab"):
        normalize_web_options({"lab": "bad;id"})
    with pytest.raises(ValueError, match="experiment"):
        normalize_web_options({"experiment": "bad space"})


def test_options_catalog_reports_schema_defaults_and_groups():
    catalog = options_catalog()
    assert catalog["schema"] == SCHEMA_LAUNCH
    assert catalog["modes"] == ["pentest", "redteam", "ctf"]
    assert "skills" in catalog["groups"]
    assert catalog["defaults"]["skills"] == []
    assert any(row["flag"] == "--skills" for row in catalog["options"])
    assert any(row["flag"] == "--no-confirm-destructive" for row in catalog["options"])


def test_validate_loop_options_merges_additive_options():
    from modules.loop_manager import LoopValidationError, validate_loop_options

    out = validate_loop_options(
        {"mode": "ctf", "skills": ["web"], "lab": "gym_ad_lab_chain", "confirm_destructive": False},
        ".",
    )
    assert out["mode"] == "ctf"
    assert out["skills"] == ["web"]
    assert out["lab"] == "gym_ad_lab_chain"
    assert out["confirm_destructive"] is False
    with pytest.raises(LoopValidationError):
        validate_loop_options({"lab": "bad;id"}, ".")
