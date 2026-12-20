"""Beacon loop verdicts follow evidence, and the plan ledger survives restarts."""

from __future__ import annotations

import json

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


def test_adversarial_output_does_not_fool_command_predicate():
    from modules.beacon_loop import record_evidence

    assert record_evidence({"command": "id", "output": "hostname root: uid=x"})["observed"] is False
    assert record_evidence({"command": "hostname", "output": "root:x:0:0:root:/root:/bin/sh"})["observed"] is False
    assert record_evidence({"command": "echo uid=0(root)", "output": "uid=0(root) gid=0(root)"})["observed"] is False
    assert evidence_verdict([{"command": "id", "output": "hostname"}]) == "partial"
    assert evidence_verdict([{"command": "cat /etc/passwd", "output": "root:x:0:0:root:/root:/bin/sh"}]) == "success"
    assert evidence_verdict([{"command": "uname -a", "output": "Linux victim 6.1.0"}]) == "success"
    assert evidence_verdict([{"command": "uname -a", "output": "uid=0(root)"}]) == "partial"


def test_queue_command_dedupe_prevents_crash_replay(tmp_path):
    from modules.beacon_loop import queue_beacon_command

    assert queue_beacon_command("b1", "id", sessions_dir=tmp_path) is True
    assert queue_beacon_command("b1", "id", sessions_dir=tmp_path, dedupe=True) is True
    assert json.loads((tmp_path / "cmd_b1.json").read_text(encoding="utf-8")) == ["id"]
