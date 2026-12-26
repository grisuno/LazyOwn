"""Adversarial falsification, anti-deception scoring and quarantine contracts."""

from __future__ import annotations

import pytest

from modules.loop import falsifier, paths


@pytest.fixture()
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(paths, "store_path", lambda name: tmp_path / name)
    return tmp_path


def test_deception_score_signals_and_definitive_flag(isolated_store):
    canary = falsifier.deception_score({"text": "canary token reached", "honeytoken_hit": True})
    assert canary["definitive"] is True
    assert canary["quarantine"] is True
    assert canary["score"] >= 0.9

    weak = falsifier.deception_score(
        {"text": "found passwords.xlsx open on share", "auth_required": False, "duration_sec": 1.0}
    )
    ids = {row["id"] for row in weak["signals"]}
    assert {"pre_auth_credential_bait", "too_easy_win"} <= ids
    assert weak["definitive"] is False
    assert weak["quarantine"] is False

    contradicted = falsifier.deception_score(
        {"text": "service claim", "behavior_verdict": "contradicted"}
    )
    assert any(row["id"] == "behavior_contradicted" for row in contradicted["signals"])


def test_assess_finding_quarantines_only_definitive_in_shadow(tmp_path, monkeypatch, isolated_store):
    monkeypatch.setattr(
        falsifier,
        "_config",
        lambda: {
            "enabled": True,
            "mode": "shadow",
            "enforce": False,
            "quarantine": True,
            "threshold": 0.6,
            "too_easy_sec": 3.0,
            "challenger": False,
        },
    )
    weak = falsifier.assess_finding("finding-weak", {"text": "too easy", "duration_sec": 1.0}, task_id="t1")
    assert weak["quarantined"] is False
    strong = falsifier.assess_finding(
        "finding-strong", {"text": "honeytoken accessed", "honeytoken_hit": True}, task_id="t1"
    )
    assert strong["quarantined"] is True
    assert falsifier.is_quarantined("finding-strong") is True
    assert falsifier.quarantine_path().stat().st_mode & 0o777 == 0o600
    assert falsifier.list_quarantined(task_id="t1")[0]["key"] == "finding-strong"
    assert falsifier.clear_quarantine("finding-strong") is True
    assert falsifier.is_quarantined("finding-strong") is False

    monkeypatch.setattr(
        falsifier,
        "_config",
        lambda: {
            "enabled": True,
            "mode": "enforce",
            "enforce": True,
            "quarantine": True,
            "threshold": 0.3,
            "too_easy_sec": 3.0,
            "challenger": False,
        },
    )
    enforced = falsifier.assess_finding("finding-weak", {"text": "too easy", "duration_sec": 1.0}, task_id="t1")
    assert enforced["quarantined"] is True


def test_retest_distinct_uses_an_unused_check_kind(isolated_store):
    calls = []

    def _executor(command):
        calls.append(command)
        return "hidden service banner"

    result = falsifier.retest_distinct(
        "ssh service 10.0.0.5:22",
        "",
        used_kinds=["tcp_probe"],
        executor=_executor,
    )
    assert result["distinct"] is True
    assert result["kind"] == "banner_probe"
    assert calls and result["verdict"] == "reproduced"
    exhausted = falsifier.retest_distinct(
        "ssh service 10.0.0.5:22",
        "",
        used_kinds=["tcp_probe", "banner_probe", "nmap_sv", "http_probe"],
        executor=_executor,
    )
    assert exhausted["distinct"] is False


def test_challenger_review_is_opt_in_and_parses_verdict(isolated_store, monkeypatch):
    monkeypatch.setattr(falsifier, "_config", lambda: {"challenger": False})
    assert falsifier.challenger_review("finding", "evidence")["verdict"] == "disabled"
    monkeypatch.setattr(falsifier, "_config", lambda: {"challenger": True})
    result = falsifier.challenger_review("finding", "evidence", complete_fn=lambda prompt: "REJECT: looks like a decoy")
    assert result["available"] is True and result["verdict"] == "reject"


def test_sacrificial_proof_gate_for_deceptive_credential(isolated_store, monkeypatch):
    monkeypatch.setattr(
        falsifier,
        "_config",
        lambda: {
            "enabled": True,
            "mode": "enforce",
            "enforce": True,
            "quarantine": True,
            "threshold": 0.6,
            "too_easy_sec": 3.0,
            "challenger": False,
        },
    )
    context = {"text": "honeytoken credential candidate", "target_host": "10.0.0.9"}
    assert falsifier.requires_sacrificial_proof(context) is True
    assert falsifier.credential_reuse_allowed("cred-1", context) is False
    row = falsifier.record_sacrificial_proof("cred-1", host="10.0.0.9", service="smb", ok=True)
    assert row is not None
    assert falsifier.has_sacrificial_proof("cred-1", host="10.0.0.9") is True
    assert falsifier.credential_reuse_allowed("cred-1", context) is True
    assert falsifier.sacrificial_proofs_path().stat().st_mode & 0o777 == 0o600
