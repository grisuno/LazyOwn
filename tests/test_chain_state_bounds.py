"""Checkpoint durability: bounded, valid JSON and unique run ids."""

from __future__ import annotations

import json

from modules import chain_state


def test_oversized_checkpoint_stays_valid_and_bounded(tmp_path):
    state = {
        "run_id": "r1",
        "chain": "apt_test",
        "steps": [{"id": f"s{i}", "output": "x" * 5000} for i in range(200)],
        "variables": {f"k{i}": "y" * 1000 for i in range(200)},
    }
    path = chain_state.write_checkpoint(tmp_path, state)
    raw = path.read_text(encoding="utf-8")
    assert len(raw.encode("utf-8")) <= chain_state._MAX_CHECKPOINT_BYTES
    data = json.loads(raw)
    assert data["run_id"] == "r1"
    assert data["chain"] == "apt_test"


def test_run_ids_do_not_collide_within_one_second():
    ids = {chain_state.new_run_id("same_chain") for _ in range(50)}
    assert len(ids) == 50


def test_single_oversized_step_cannot_wedge_the_bounding(tmp_path):
    state = {"run_id": "r2", "chain": "apt_test", "steps": [{"id": "s0", "output": "x" * 600_000}]}
    path = chain_state.write_checkpoint(tmp_path, state)
    raw = path.read_text(encoding="utf-8")
    assert len(raw.encode("utf-8")) <= chain_state._MAX_CHECKPOINT_BYTES
    data = json.loads(raw)
    assert data["run_id"] == "r2"
    assert data["chain"] == "apt_test"


def test_oversized_mandatory_string_stays_valid(tmp_path):
    state = {"run_id": "r3", "chain": "apt_test", "reason": "y" * 900_000, "steps": []}
    path = chain_state.write_checkpoint(tmp_path, state)
    raw = path.read_text(encoding="utf-8")
    assert len(raw.encode("utf-8")) <= chain_state._MAX_CHECKPOINT_BYTES
    data = json.loads(raw)
    assert data["run_id"] == "r3"
    assert data["truncated"] is True
