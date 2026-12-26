"""Single source of truth for host-bound credentials."""

from __future__ import annotations

import json
from pathlib import Path

from core.credential_source import (
    preferred_credential,
    preferred_pair,
    redact_known_text,
    resolve_for_host,
    summarize_for_prompt,
)


def _write_state(root: Path, credentials: list[dict], hosts: dict | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "world_model.json").write_text(
        json.dumps({"hosts": hosts or {}, "credentials": credentials}),
        encoding="utf-8",
    )


def test_resolve_merges_payload_and_host_only_world_credentials(tmp_path):
    _write_state(
        tmp_path,
        [
            {"value": "svc:WorldPass1!", "host": "10.0.0.5", "service": "ssh", "confirmed": True},
            {"value": "other:OtherPass1!", "host": "10.0.0.6", "confirmed": True},
            {"value": "ops:GlobalPass1!", "host": "", "confirmed": True},
        ],
    )
    payload = {"start_user": "operator", "start_pass": "PayloadPass1!"}
    rows = resolve_for_host("10.0.0.5", payload=payload, sessions_dir=tmp_path)
    users = {row.username for row in rows}
    assert users == {"operator", "svc"}
    assert all(row.host == "10.0.0.5" for row in rows)
    assert "OtherPass1!" not in {row.secret for row in rows}
    assert "GlobalPass1!" not in {row.secret for row in rows}


def test_socket_noise_and_placeholders_are_excluded(tmp_path):
    many = [{"value": f"user{i}:Pass{i}!", "host": "10.0.0.1"} for i in range(25)]
    many.append({"value": "confirmed:RightPass1!", "host": "10.0.0.1", "confirmed": True})
    _write_state(tmp_path, many)
    rows = resolve_for_host("10.0.0.1", payload={}, sessions_dir=tmp_path)
    assert [row.username for row in rows] == ["confirmed"]

    _write_state(
        tmp_path,
        [
            {"value": "admin:password", "host": "10.0.0.2"},
            {"value": "change_me:realpass", "host": "10.0.0.2"},
            {"value": "admin:RealPass2!", "host": "10.0.0.2"},
        ],
    )
    rows = resolve_for_host("10.0.0.2", payload={}, sessions_dir=tmp_path)
    assert [(row.username, row.password) for row in rows] == [("admin", "RealPass2!")]


def test_preferred_pair_payload_wins_and_unseals_sealed_values(tmp_path, monkeypatch):
    _write_state(tmp_path, [{"value": "wm:WorldPass1!", "host": "10.0.0.5", "confirmed": True}])
    payload = {"start_user": "operator", "start_pass": "LAZYOWN_VAULT_V1:sealed"}
    monkeypatch.setattr(
        "core.credential_vault.unseal_value",
        lambda value: "PayloadPass1!" if str(value).startswith("LAZYOWN_VAULT_V1:") else value,
    )
    assert preferred_pair("10.0.0.5", payload=payload, sessions_dir=tmp_path) == ("operator", "PayloadPass1!")
    assert preferred_pair("10.0.0.99", payload=payload, sessions_dir=tmp_path) == ("operator", "PayloadPass1!")


def test_prompt_summary_hides_or_shows_secrets_by_flag(tmp_path):
    _write_state(tmp_path, [{"value": "svc:WorldSecret1!", "host": "10.0.0.5"}])
    closed = summarize_for_prompt("10.0.0.5", include_secrets=False, payload={}, sessions_dir=tmp_path)
    assert any("user=svc" in line and "password" in line for line in closed)
    assert all("WorldSecret1!" not in line for line in closed)
    opened = summarize_for_prompt("10.0.0.5", include_secrets=True, payload={}, sessions_dir=tmp_path)
    assert any("WorldSecret1!" in line and "user=svc" in line for line in opened)


def test_redact_known_text_masks_payload_and_world_secrets(tmp_path):
    _write_state(tmp_path, [{"value": "svc:WorldSecret1!", "host": "10.0.0.5"}])
    payload = {"start_user": "operator", "start_pass": "PayloadPass1!"}
    text = "prompt operator:PayloadPass1! svc:WorldSecret1! WorldSecret1!"
    masked = redact_known_text(text, payload=payload, sessions_dir=tmp_path)
    assert "PayloadPass1!" not in masked
    assert "WorldSecret1!" not in masked
    assert "<redacted>" in masked


def test_preferred_credential_exposes_hash_kind_and_secret(tmp_path):
    hashed = "a" * 40
    _write_state(tmp_path, [{"value": f"svc:{hashed}", "host": "10.0.0.5"}])
    record = preferred_credential("10.0.0.5", require_password=False, sessions_dir=tmp_path)
    assert record is not None
    assert record.kind == "hash"
    assert record.password == ""
    assert record.secret_hash == hashed
    assert record.secret == hashed
    assert preferred_credential("10.0.0.5", require_password=True, sessions_dir=tmp_path) is None
    assert preferred_pair("10.0.0.5", require_password=False, sessions_dir=tmp_path) == ("svc", hashed)
    assert preferred_pair("10.0.0.5", require_password=True, sessions_dir=tmp_path) == ("", "")


def test_preferred_credential_reports_password_kind(tmp_path):
    _write_state(tmp_path, [{"value": "svc:WorldPass1!", "host": "10.0.0.5"}])
    record = preferred_credential("10.0.0.5", sessions_dir=tmp_path)
    assert record is not None
    assert record.kind == "password"
    assert record.password == "WorldPass1!"
    assert record.secret == "WorldPass1!"


def test_payload_active_start_pair_wins_and_same_user_legacy_duplicate_is_dropped(tmp_path):
    payload = {
        "username": "Administrator",
        "password": "OldDomainPass.",
        "start_user": "Administrator",
        "start_pass": "WinboxP@ss123",
    }
    rows = resolve_for_host("192.168.122.127", payload=payload, sessions_dir=tmp_path)
    assert [(row.username, row.password) for row in rows] == [("Administrator", "WinboxP@ss123")]
