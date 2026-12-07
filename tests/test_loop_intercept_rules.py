"""Tests for intercept rule priority and strict judge parsing."""

from __future__ import annotations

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
