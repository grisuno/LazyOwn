"""Policy resolution properties bound to tla/PolicyResolution.tla."""

from __future__ import annotations

import json
import random

import pytest

from modules.loop import harness_prompts, intercept_rules

SEED = 1337
CASES_PER_PROPERTY = 300


def _model_effective(
    verdict: str,
    shadow: bool,
    guard_error: bool,
    turbo: bool,
    auto_approve: bool,
) -> tuple[str, bool]:
    original = verdict
    base = "ask" if guard_error else original
    ask_shadow = (not guard_error) and original == "ask" and base == "ask" and shadow
    human_only = guard_error or ask_shadow
    if base == "ask" and not human_only and (turbo or auto_approve):
        return "allow", human_only
    return base, human_only


def _rules_for(verdict: str, shadow: bool) -> list[intercept_rules.Rule]:
    if verdict == "deny":
        return [intercept_rules.Rule("cmd", "deny")]
    if verdict == "allow":
        return [intercept_rules.Rule("cmd", "allow")]
    rules = [intercept_rules.Rule("cmd", "ask", priority=5)]
    if shadow:
        rules.append(intercept_rules.Rule("cmd", "deny", priority=1))
    return rules


def _rank(action: str) -> int:
    return {"deny": 0, "ask": 1, "allow": 2}[action]


def test_fast_path_action_matrix():
    assert intercept_rules.fast_path_action("allow") == "allow"
    assert intercept_rules.fast_path_action("allow", turbo=True, auto_approve=True) == "allow"
    assert intercept_rules.fast_path_action("deny") == "deny"
    assert intercept_rules.fast_path_action("deny", turbo=True, auto_approve=True) == "deny"
    assert intercept_rules.fast_path_action("ask") == "ask"
    assert intercept_rules.fast_path_action("ask", turbo=True) == "allow"
    assert intercept_rules.fast_path_action("ask", auto_approve=True) == "allow"
    assert intercept_rules.fast_path_action("ask", human_only=True, turbo=True, auto_approve=True) == "ask"


def test_e00642f_shadowed_ask_is_never_turbo_approved():
    rules = [
        intercept_rules.Rule("git", "ask", priority=9, reason="confirm git"),
        intercept_rules.Rule("git push", "deny", priority=1, reason="no push"),
    ]
    resolution = intercept_rules.resolve_policy(rules, "git push origin", turbo=True, auto_approve=True)
    assert resolution.verdict == "ask"
    assert resolution.human_only is True
    assert resolution.action == "ask"
    assert resolution.fast_path == ""


def test_guard_error_is_human_only_even_with_every_fast_path():
    resolution = intercept_rules.resolve_policy(
        [],
        "nmap -sV 10.0.0.5",
        fail_action="allow",
        guard_error="broken rule",
        turbo=True,
        auto_approve=True,
    )
    assert resolution.source == "guard_error"
    assert resolution.verdict == "ask"
    assert resolution.human_only is True
    assert resolution.action == "ask"
    assert "failing closed" in resolution.reason


def test_guard_invalid_rule_marks_human_only(tmp_path, monkeypatch):
    import modules.lazy_loop as lazy_loop

    monkeypatch.setattr(lazy_loop, "_store_path", lambda name: tmp_path / name)
    guard = lazy_loop.Guard("task-policy-invalid")
    guard.rules = [{"pattern": "([", "action": "allow", "reason": "broken"}]
    decision = guard.check("Bash", "echo hello")
    assert decision["action"] == "ask"
    assert decision["source"] == "guard_error"
    assert decision["human_only"] is True


def test_resolution_matches_model_states():
    rng = random.Random(SEED)
    for _ in range(CASES_PER_PROPERTY):
        verdict = rng.choice(["allow", "ask", "deny"])
        shadow = rng.choice([False, True])
        guard_error = rng.choice([False, True])
        turbo = rng.choice([False, True])
        auto_approve = rng.choice([False, True])
        expected_action, expected_human = _model_effective(verdict, shadow, guard_error, turbo, auto_approve)
        resolution = intercept_rules.resolve_policy(
            _rules_for(verdict, shadow),
            "cmd",
            guard_error="boom" if guard_error else "",
            turbo=turbo,
            auto_approve=auto_approve,
        )
        assert resolution.action == expected_action
        assert resolution.human_only is expected_human
        if expected_action == "allow":
            assert resolution.verdict in ("allow", "ask")


def test_turbo_never_grants_what_deny_forbids():
    rng = random.Random(SEED)
    for _ in range(CASES_PER_PROPERTY):
        verdict = rng.choice(["allow", "ask", "deny"])
        shadow = rng.choice([False, True])
        guard_error = rng.choice([False, True])
        rules = _rules_for(verdict, shadow)
        full = intercept_rules.resolve_policy(
            rules,
            "cmd",
            guard_error="boom" if guard_error else "",
            turbo=False,
            auto_approve=False,
        )
        fast = intercept_rules.resolve_policy(
            rules,
            "cmd",
            guard_error="boom" if guard_error else "",
            turbo=True,
            auto_approve=True,
        )
        assert not (fast.action == "allow" and full.action == "deny")
        if verdict == "deny" or (verdict == "ask" and shadow) or guard_error:
            assert fast.action != "allow"


def test_adding_deny_never_widens_permissions():
    rng = random.Random(SEED)
    priorities = [-10, 0, 5, 10]
    for _ in range(CASES_PER_PROPERTY):
        verdict = rng.choice(["allow", "ask", "deny"])
        shadow = rng.choice([False, True])
        rules = _rules_for(verdict, shadow)
        if rng.choice([False, True]):
            rules = []
        turbo = rng.choice([False, True])
        auto_approve = rng.choice([False, True])
        fail_action = rng.choice(["allow", "deny"])
        guard_error = rng.choice([False, True])
        before = intercept_rules.resolve_policy(
            rules,
            "cmd",
            fail_action=fail_action,
            guard_error="boom" if guard_error else "",
            turbo=turbo,
            auto_approve=auto_approve,
        )
        deny = intercept_rules.Rule("cmd", "deny", priority=rng.choice(priorities))
        after = intercept_rules.resolve_policy(
            rules + [deny],
            "cmd",
            fail_action=fail_action,
            guard_error="boom" if guard_error else "",
            turbo=turbo,
            auto_approve=auto_approve,
        )
        assert _rank(after.action) <= _rank(before.action)


@pytest.mark.parametrize("program", ["bash -c", "python3 -c", "sh -c", "perl -e"])
def test_rule_construction_refuses_argv_allow_for_code_runners(program):
    pattern = json.dumps(program.split())
    assert intercept_rules.rule_construction_error(pattern, "allow", "argv_prefix")
    assert not intercept_rules.rule_construction_error(pattern, "deny", "argv_prefix")


def test_rule_construction_accepts_safe_and_regex_forms():
    assert intercept_rules.rule_construction_error('["curl"]', "allow", "argv_prefix") == ""
    assert intercept_rules.rule_construction_error("bash", "allow", "regex") == ""
    assert intercept_rules.rule_construction_error('["curl"]', "allow", "argv_prefix") == ""
    assert intercept_rules.rule_construction_error('["curl"]', "maybe", "argv_prefix")


def test_catalogue_override_never_leaks_literal_or_missing_runtime():
    rng = random.Random(SEED)
    tokens = ["Rhost", "Lhost", "Target"]
    default = harness_prompts.render_default("planner", {"Goal": "own the lab"})
    for _ in range(CASES_PER_PROPERTY):
        requested = {token for token in tokens if rng.choice([False, True])}
        supplied = {token for token in tokens if rng.choice([False, True])}
        override = "override " + " ".join("{{" + token + "}}" for token in sorted(requested))
        values = {"Goal": "own the lab"}
        values.update({token: f"value-{token}" for token in supplied})
        result = harness_prompts.resolve("planner", override, values)
        if requested <= supplied:
            assert result.startswith("override")
            assert "{{" not in result
        else:
            assert result == default
            assert "{{" not in result


def test_command_pipeline_holds_human_only_even_with_auto_approve():
    from types import SimpleNamespace

    from modules.loop import command_pipeline

    class _Guard:
        def check(self, *args, **kwargs):
            return {"action": "ask", "reason": "human only", "human_only": True}

    class _Activity:
        def emit(self, *args, **kwargs):
            return None

    class _Worker:
        name = "w1"
        guard = _Guard()
        activity = _Activity()

        def _target_for(self, intent):
            return ""

        def _scope_allows_target(self, target):
            return True

        def _denied(self, command):
            return ""

        def _sudo_guard(self, intent, command):
            return True, ""

        def _auto_approve(self, command):
            return True

        def _turbo_enabled(self):
            return True

    pipeline = command_pipeline.CommandPipeline(_Worker())
    held = pipeline.preflight(SimpleNamespace(node_id=1), "git push origin")
    assert held == command_pipeline.HELD_FOREGROUND_MESSAGE
