"""Beacon loop verdicts follow evidence, and the plan ledger survives restarts."""

from __future__ import annotations

from modules.beacon_loop import (
    evidence_verdict,
    load_plan_ledger,
    save_plan_ledger,
)


def test_no_records_is_aborted():
    assert evidence_verdict([]) == "aborted"


def test_output_without_foothold_marker_is_partial():
    assert evidence_verdict([{"output": "Linux victim 6.1.0"}]) == "partial"


def test_shell_marker_is_success():
    assert evidence_verdict([{"output": "uid=0(root) gid=0(root)"}]) == "success"


def test_windows_marker_is_success():
    assert evidence_verdict([{"output": "nt authority\\system"}]) == "success"


def test_plan_ledger_round_trips(tmp_path):
    save_plan_ledger("beacon-1", ["id", "uname -a"], tmp_path)
    assert load_plan_ledger("beacon-1", tmp_path) == ["id", "uname -a"]


def test_missing_ledger_is_empty(tmp_path):
    assert load_plan_ledger("absent", tmp_path) == []
