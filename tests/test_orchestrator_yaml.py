"""Orchestrator YAML BDD contract: profiles, stages, limits and CLI wiring.

Every scenario states Given, When, Then. YAML is the default source;
payload overrides win. The engine and the admin console read the same
resolved view.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from modules.loop import paths as loop_paths

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def payload_store(monkeypatch):
    """In-memory payload so profile writes stay sandboxed."""
    store = {"payload": {"rhost": "127.0.0.1"}}

    def _load(target=None):
        return dict(store["payload"])

    def _save(data, target=None):
        store["payload"] = dict(data)

    import core.config

    monkeypatch.setattr(core.config, "load_payload", _load)
    monkeypatch.setattr(core.config, "save_payload", _save)
    import modules.orchestrator_config as config

    config.reload()
    yield store
    config.reload()


def test_shipped_yaml_declares_required_profiles(payload_store):
    """Given the shipped YAML, When profiles load, Then the four profiles exist."""
    from modules import orchestrator_config as config

    profiles = config.profiles()
    assert {"default", "stealth", "lab", "gym"} <= set(profiles)
    assert profiles["default"]["limits"]["rounds"] > 0
    assert profiles["gym"]["sinks"]["intel_graph"] is True


def test_payload_profile_overrides_yaml(payload_store):
    """Given the payload names a profile, When limits resolve, Then that profile wins."""
    from modules import orchestrator_config as config

    assert config.active_profile() == "default"
    config.set_profile("gym")
    assert config.active_profile() == "gym"
    assert config.limits()["rounds"] == 15
    assert payload_store["payload"]["orchestrator"]["profile"] == "gym"


def test_stage_params_resolve_and_payload_still_overrides(payload_store):
    """Given a profile, When a stage is read, Then its params resolve; payload can disable it."""
    from modules import orchestrator_config as config

    config.set_profile("stealth")
    assert config.stage_params("retest")["limit"] == 1
    assert config.limits()["intel_sync_sec"] == 30
    config.set_stage("retest", False)
    assert config.stage_enabled("retest") is False
    assert config.stages()["retest"]["params"]["limit"] == 1


def test_profile_inheritance_merges_stages_and_limits(payload_store, tmp_path, monkeypatch):
    """Given a child profile extends a parent, When resolved, Then parent defaults survive."""
    from modules import orchestrator_config as config

    document = {
        "version": 1,
        "default_profile": "base",
        "stages": {
            "planner": {"enabled": True, "label": "Planner", "fires_when": "round", "params": {"max_intents": 4}},
            "retest": {"enabled": True, "label": "Retest", "fires_when": "round", "params": {"limit": 3}},
        },
        "profiles": {
            "base": {
                "description": "base",
                "limits": {"rounds": 4, "workers": 2},
                "budget": {"max_rounds": 4},
                "chain": "apt_chain",
                "playbook": "rocke",
                "sinks": {"world_model": True},
            },
            "child": {
                "description": "child",
                "extends": "base",
                "stages": {"retest": {"params": {"limit": 1}}},
                "limits": {"rounds": 8},
            },
        },
    }
    import yaml

    target = tmp_path / "orchestrator.yaml"
    target.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(config, "ORCHESTRATOR_YAML_PATH", target)
    config.reload()
    config.set_profile("child")
    assert config.limits()["rounds"] == 8
    assert config.limits()["workers"] == 2
    assert config.stage_params("retest")["limit"] == 1
    assert config.chain_defaults()["chain"] == "apt_chain"


def test_unknown_profile_is_rejected_and_payload_falls_back(payload_store):
    """Given an unknown profile, When set, Then it raises; a stale payload falls back."""
    from modules import orchestrator_config as config

    with pytest.raises(KeyError):
        config.set_profile("ghost")
    payload_store["payload"]["orchestrator"] = {"profile": "ghost"}
    config.reload()
    assert config.active_profile() == "default"


def test_validate_config_rejects_unknown_version_and_bad_stage():
    """Given malformed YAML, When validated, Then errors name the problem."""
    from modules import orchestrator_config as config

    errors = config.validate_config({"version": 9, "default_profile": "x", "profiles": {}})
    assert any("version" in error for error in errors)
    errors = config.validate_config(
        {
            "version": 1,
            "default_profile": "x",
            "profiles": {"x": {"limits": {"rounds": "many"}, "stages": {"ghost": {"enabled": True}}}},
        }
    )
    assert any("rounds" in error for error in errors)
    assert any("ghost" in error for error in errors)


def test_engine_uses_profile_limits(payload_store, monkeypatch, tmp_path):
    """Given the gym profile, When the engine starts, Then its limits follow the YAML."""
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    engine = loop.LazyLoopEngine()
    engine.apply_profile("gym")
    assert engine.profile_name == "gym"
    assert engine.retest_limit == 4
    assert engine.enrich_limit == 3
    assert engine.worker_cap == 4
    assert engine.heartbeat_sec == 300.0
    assert engine.debounce_sec == 0.2


def test_runner_parses_profile_and_resolves_defaults(payload_store):
    """Given --profile without rounds, When defaults resolve, Then profile limits fill the gap."""
    from modules import orchestrator_config as config
    from modules.lazy_runner import parse_loop_line, resolve_loop_defaults

    config.set_profile("gym")
    parsed = parse_loop_line("--profile gym --target 127.0.0.1 'gain access'")
    assert parsed.profile == "gym"
    assert parsed.rounds_set is False
    resolved = resolve_loop_defaults(parsed)
    assert resolved.rounds == 15
    assert resolved.workers == 4

    explicit = parse_loop_line("--profile gym --rounds 2 --workers 1 'gain access'")
    resolved = resolve_loop_defaults(explicit)
    assert resolved.rounds == 2
    assert resolved.workers == 1


def test_admin_console_switches_profile(payload_store):
    """Given the console, When a profile is activated, Then the payload and rows agree."""
    from cli.lazy_orchestrator import LazyOrchestratorApp
    from modules import orchestrator_config as config

    app = LazyOrchestratorApp()
    assert app.activate_profile("lab") is True
    assert config.active_profile() == "lab"
    assert any(row["name"] == "lab" and row["active"] for row in app.profile_rows())
    assert app.activate_profile("ghost") is False


def test_payload_sink_toggles_override_profile(payload_store):
    """Given payload sink toggles, When resolved, Then they beat YAML and legacy aliases map."""
    from modules import orchestrator_config as config

    assert config.sinks()["killchain"] is True
    payload_store["payload"].setdefault("orchestrator", {})["sinks"] = {
        "killchain": False,
        "asset_graph": False,
    }
    config.reload()
    resolved = config.sinks()
    assert resolved["killchain"] is False
    assert resolved["attack_graph"] is False
    assert resolved["world_model"] is True


def test_environment_resolution_applies_and_restores(payload_store, monkeypatch, tmp_path):
    """Given profile and payload values, When applied, Then explicit exports win and are restored."""
    from modules import orchestrator_config as config

    install_root = tmp_path / "ad-lab"
    payload_store["payload"].setdefault("orchestrator", {})["environment"] = {
        "LAZYOWN_AUTONOMOUS": True,
        "AUTO_CHAIN_SELECTOR": False,
        "AD_LAB_INSTALL_PATH": str(install_root),
    }
    config.reload()
    resolved = config.environment()
    assert resolved["LAZYOWN_AUTONOMOUS"] == "1"
    assert resolved["AUTO_CHAIN_SELECTOR"] == "0"
    assert resolved["AUTO_CHAIN_SELECTOR_LAB"] == "1"
    assert config.ad_lab_install_path() == install_root

    for key in config.FALLBACK_ENVIRONMENT:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AUTO_CHAIN_SELECTOR_LAB", "0")
    with config.applied_environment() as applied:
        assert os.environ["AUTO_CHAIN_SELECTOR"] == applied["AUTO_CHAIN_SELECTOR"] == "0"
        assert os.environ["AUTO_CHAIN_SELECTOR_LAB"] == "0"
        assert os.environ["AD_LAB_INSTALL_PATH"] == str(install_root)
        with config.applied_environment():
            assert os.environ["AUTO_CHAIN_SELECTOR"] == "0"
        assert os.environ["AUTO_CHAIN_SELECTOR"] == "0"
    assert "AUTO_CHAIN_SELECTOR" not in os.environ
    assert "AD_LAB_INSTALL_PATH" not in os.environ
    assert os.environ["AUTO_CHAIN_SELECTOR_LAB"] == "0"


def test_ad_lab_install_path_honours_explicit_export(payload_store, monkeypatch, tmp_path):
    """Given an exported AD path, When resolved, Then the operator export wins."""
    from modules import orchestrator_config as config

    payload_store["payload"].setdefault("orchestrator", {})["environment"] = {
        "AD_LAB_INSTALL_PATH": str(tmp_path / "configured")
    }
    config.reload()
    exported = tmp_path / "exported"
    monkeypatch.setenv("AD_LAB_INSTALL_PATH", str(exported))
    assert config.ad_lab_install_path() == exported


def test_validate_config_rejects_bad_environment(payload_store):
    """Given malformed environment knobs, When validated, Then the profile is rejected."""
    from modules import orchestrator_config as config

    errors = config.validate_config(
        {
            "version": 1,
            "default_profile": "x",
            "profiles": {
                "x": {
                    "environment": {
                        "AUTO_CHAIN_SELECTOR": "yes",
                        "AD_LAB_INSTALL_PATH": " ",
                        "UNKNOWN_KNOB": True,
                    }
                }
            },
        }
    )
    assert any("AUTO_CHAIN_SELECTOR" in error for error in errors)
    assert any("AD_LAB_INSTALL_PATH" in error for error in errors)
    assert any("UNKNOWN_KNOB" in error for error in errors)


def test_lazymode_config_precedence(payload_store):
    """Given profile, legacy payload and structured payload, When resolved, Then each layer wins in order."""
    from modules import orchestrator_config as config

    config.set_profile("stealth")
    resolved = config.lazymode_config()
    assert resolved["timeout_sec"] == 120.0
    assert resolved["repair_attempts"] == 2

    payload_store["payload"]["loop_lazymode_timeout"] = 45
    config.reload()
    assert config.lazymode_config()["timeout_sec"] == 45.0

    payload_store["payload"]["orchestrator"] = {
        "profile": "stealth",
        "lazymode": {"timeout_sec": 33, "repair_attempts": 7, "backend": "LlamaCpp"},
    }
    config.reload()
    resolved = config.lazymode_config()
    assert resolved["timeout_sec"] == 33.0
    assert resolved["repair_attempts"] == 7
    assert resolved["backend"] == "llamacpp"


def test_lazymode_config_clamps_values(payload_store):
    """Given out-of-range or malformed values, When resolved, Then safe fallbacks win."""
    from modules import orchestrator_config as config

    payload_store["payload"]["orchestrator"] = {
        "lazymode": {"max_tokens": 0, "timeout_sec": -1, "repair_attempts": 99, "enabled": "off"},
    }
    config.reload()
    resolved = config.lazymode_config()
    assert resolved["enabled"] is False
    assert resolved["max_tokens"] == config.FALLBACK_LAZYMODE["max_tokens"]
    assert resolved["timeout_sec"] == config.FALLBACK_LAZYMODE["timeout_sec"]
    assert resolved["repair_attempts"] == 8


def test_document_cache_invalidated_by_reload(payload_store, tmp_path, monkeypatch):
    """Given a cached YAML document, When it changes and reload runs, Then the new value is visible."""
    import yaml

    from modules import orchestrator_config as config

    target = tmp_path / "orchestrator.yaml"
    target.write_text(yaml.safe_dump({"version": 1, "profiles": {"default": {"limits": {"rounds": 3}}}}))
    monkeypatch.setattr(config, "ORCHESTRATOR_YAML_PATH", target)
    config.reload()
    assert config.limits()["rounds"] == 3
    target.write_text(yaml.safe_dump({"version": 1, "profiles": {"default": {"limits": {"rounds": 7}}}}))
    config.reload()
    assert config.limits()["rounds"] == 7


def test_document_cache_expires_with_ttl(payload_store, tmp_path, monkeypatch):
    """Given a cached document, When the TTL lapses, Then the file is re-read without reload."""
    import yaml

    from modules import orchestrator_config as config

    clock = {"now": 1000.0}
    monkeypatch.setattr(config.time, "monotonic", lambda: clock["now"])
    target = tmp_path / "orchestrator.yaml"
    target.write_text(yaml.safe_dump({"version": 1, "profiles": {"default": {"limits": {"rounds": 3}}}}))
    monkeypatch.setattr(config, "ORCHESTRATOR_YAML_PATH", target)
    config.reload()
    assert config.limits()["rounds"] == 3
    target.write_text(yaml.safe_dump({"version": 1, "profiles": {"default": {"limits": {"rounds": 7}}}}))
    assert config.limits()["rounds"] == 3
    clock["now"] += config.CACHE_TTL_SEC + 1
    assert config.limits()["rounds"] == 7


def test_builtin_verb_honors_catalog_toggle_without_payload_override(payload_store, monkeypatch):
    """Given a catalog-disabled builtin, When resolved, Then it is disabled until overridden."""
    from modules import orchestrator_config as config
    from modules import verb_catalog

    monkeypatch.setattr(
        verb_catalog,
        "entries",
        lambda config=None: {"auto_pwn": {"enabled": False, "description": "catalog says off", "source": "builtin"}},
    )
    config.reload()
    entry = config.verb_config("auto_pwn")
    assert entry is not None and entry["enabled"] is False
    config.upsert_verb("auto_pwn", enabled=True)
    assert config.verb_config("auto_pwn")["enabled"] is True
