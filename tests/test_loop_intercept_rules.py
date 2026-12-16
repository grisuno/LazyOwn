"""Tests for intercept rule priority and strict judge parsing."""

from __future__ import annotations

import pytest

from modules.loop import intercept_rules


def test_higher_priority_rule_wins():
    rules = [
        intercept_rules.Rule(r"nmap", "allow", priority=1),
        intercept_rules.Rule(r"nmap", "deny", priority=9),
    ]
    decision = intercept_rules.decide(rules, "nmap -sV 10.0.0.5")
    assert decision == {"verdict": "deny", "reason": "", "source": "rule"}


def test_no_rule_no_judge_fails_closed():
    decision = intercept_rules.decide([], "rm -rf /")
    assert decision["verdict"] == "deny"
    assert decision["source"] == "fail_policy"


def test_judge_ask_requires_comment():
    assert intercept_rules.parse_verdict("ask: this needs approval") == {
        "verdict": "ask",
        "comment": "this needs approval",
    }
    assert intercept_rules.parse_verdict("ask") is None
    assert intercept_rules.parse_verdict('{"verdict": "allow"}') is None


def test_json_judge_verdict():
    parsed = intercept_rules.parse_verdict('{"verdict": "deny", "comment": "out of scope"}')
    assert parsed["verdict"] == "deny"
    assert parsed["comment"] == "out of scope"


def test_first_match_keeps_insertion_order_on_ties():
    rules = [
        intercept_rules.Rule(r"smb", "ask", priority=5, reason="first"),
        intercept_rules.Rule(r"smb", "allow", priority=5, reason="second"),
    ]
    assert intercept_rules.first_match(rules, "smbclient -L host").reason == "first"


def test_guard_check_uses_priority_rules(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop, "_store_path", lambda name: tmp_path / name)
    guard = loop.Guard("task-rules")
    guard.add_rule(r"nmap", "allow", priority=1)
    guard.add_rule(r"nmap", "deny", priority=9, reason="blocked scan")

    decision = guard.check("Bash", "nmap -sV 10.0.0.5")

    assert decision["action"] == "deny"
    assert decision["reason"] == "blocked scan"


def test_argv_prefix_matches_only_simple_exact_prefix():
    rule = intercept_rules.Rule('["git", "push"]', "ask", kind="argv_prefix")
    assert rule.matches("git push --force origin main")
    assert not rule.matches("git -C /repo push")
    assert not rule.matches("git push | tee log")
    assert not rule.matches("echo $(git push)")
    assert not rule.matches("git pushx")


def test_argv_prefix_validation_rejects_bad_patterns():
    assert intercept_rules.Rule("git push", "ask", kind="argv_prefix").compile_error()
    assert intercept_rules.Rule("[]", "ask", kind="argv_prefix").compile_error()
    assert intercept_rules.Rule('["a","b"]', "ask", kind="argv_prefix").compile_error() == ""


def test_guard_adds_argv_prefix_rule(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop, "_store_path", lambda name: tmp_path / name)
    guard = loop.Guard("task-argv")
    guard.add_rule('["curl", "-X", "POST"]', "deny", reason="no posts", kind="argv_prefix")
    assert guard.check("Bash", "curl -X POST http://10.0.0.5/")["action"] == "deny"
    assert guard.check("Bash", "curl -s http://10.0.0.5/")["action"] == "allow"


def test_always_allow_denylist_normalizes_program_names():
    assert intercept_rules.argv_allow_denied("/usr/bin/python3.11")
    assert intercept_rules.argv_allow_denied("sqlmap.py")
    assert intercept_rules.argv_allow_denied("NMAP.EXE")
    assert intercept_rules.argv_allow_denied("mkfs.ext4")
    assert intercept_rules.argv_allow_denied("sudo")
    assert not intercept_rules.argv_allow_denied("curl")
    assert not intercept_rules.argv_allow_denied("nmapx")


def test_guard_refuses_to_always_allow_a_denylisted_program(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop, "_store_path", lambda name: tmp_path / name)
    guard = loop.Guard("task-deny")
    with pytest.raises(ValueError):
        guard.add_rule('["bash", "-c"]', "allow", kind="argv_prefix")
    with pytest.raises(ValueError):
        guard.add_rule('["python3.11"]', "allow", kind="argv_prefix")
    guard.add_rule('["curl"]', "allow", kind="argv_prefix")
    assert any(rule["pattern"] == '["curl"]' for rule in guard.rules)


def test_human_only_ask_shadowing_deny():
    rules = [
        intercept_rules.Rule(r"git", "ask", priority=9),
        intercept_rules.Rule(r"git push", "deny", priority=1),
    ]
    assert intercept_rules.human_only(rules, "git push origin")
    assert not intercept_rules.human_only(rules, "git status")
    assert not intercept_rules.human_only([intercept_rules.Rule(r"nmap", "ask")], "nmap -sV x")


def test_human_only_deny_may_match_compound_command():
    rules = [
        intercept_rules.Rule(r"scan", "ask", priority=9),
        intercept_rules.Rule('["rm"]', "deny", priority=1, kind="argv_prefix"),
    ]
    assert intercept_rules.human_only(rules, "scan && rm -rf /tmp/x")
    assert not intercept_rules.human_only(rules, "scan && echo x")


def test_guard_marks_human_only_ask(tmp_path, monkeypatch):
    import modules.lazy_loop as loop

    monkeypatch.setattr(loop, "_store_path", lambda name: tmp_path / name)
    guard = loop.Guard("task-human")
    guard.add_rule(r"push", "ask", priority=9)
    guard.add_rule('["git", "push"]', "deny", priority=1, kind="argv_prefix")

    decision = guard.check("Bash", "git push origin")

    assert decision["action"] == "ask"
    assert decision["human_only"] is True
