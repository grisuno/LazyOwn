"""The lazy_orchestrator creds_in_prompt switch."""

from __future__ import annotations


def test_default_is_off_even_when_payload_is_empty(monkeypatch):
    import core.config as core_config
    import modules.orchestrator_config as config

    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: {})
    config.reload()
    assert config.FALLBACK_LAZYMODE["creds_in_prompt"] is False
    assert config.lazymode_config()["creds_in_prompt"] is False


def test_legacy_payload_key_and_structured_override(monkeypatch):
    import core.config as core_config
    import modules.orchestrator_config as config

    store = {"payload": {"loop_lazymode_creds_in_prompt": True}}
    monkeypatch.setattr(core_config, "load_payload", lambda *a, **k: dict(store["payload"]))
    config.reload()
    assert config.lazymode_config()["creds_in_prompt"] is True

    store["payload"] = {"orchestrator": {"lazymode": {"creds_in_prompt": False}}}
    config.reload()
    assert config.lazymode_config()["creds_in_prompt"] is False

    store["payload"] = {"orchestrator": {"lazymode": {"creds_in_prompt": "on"}}}
    config.reload()
    assert config.lazymode_config()["creds_in_prompt"] is True


def test_payload_schema_and_tui_expose_the_flag():
    from cli.orchestrator_assets_common import CONFIG_FIELDS
    from core.payload_schema import coerce_value, validate_value

    assert coerce_value("loop_lazymode_creds_in_prompt", True) is True
    assert validate_value("loop_lazymode_creds_in_prompt", True) is None
    assert any(field.key == "loop_lazymode_creds_in_prompt" for field in CONFIG_FIELDS)


def test_profile_validation_rejects_non_boolean(monkeypatch):
    import modules.orchestrator_config as config

    errors = config.validate_config(
        {
            "version": 1,
            "default_profile": "default",
            "profiles": {"default": {"lazymode": {"creds_in_prompt": "yes"}}},
            "stages": {},
        }
    )
    assert any("creds_in_prompt" in error for error in errors)
