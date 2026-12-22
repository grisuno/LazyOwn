"""Contracts for shared CLI argument and lab helpers."""

from __future__ import annotations

from cli.commands._base import consume_bool_flag, consume_option


def test_consume_option_removes_pair_and_handles_edges():
    args = ["run", "--only", "a,b", "--dry-run"]
    assert consume_option(args, "only") == "a,b"
    assert args == ["run", "--dry-run"]
    assert consume_option(args, "--missing") is None
    trailing = ["verify", "--only"]
    assert consume_option(trailing, "only") == ""
    assert trailing == ["verify"]


def test_consume_bool_flag_removes_single_occurrence():
    args = ["--dry-run", "run", "--dry-run"]
    assert consume_bool_flag(args, "dry-run") is True
    assert args == ["run", "--dry-run"]
    assert consume_bool_flag(args, "--missing") is False
