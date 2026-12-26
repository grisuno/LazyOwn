"""Public headless-unsafe verb API used by command_surface."""

from __future__ import annotations


def test_verb_policy_public_headless_api():
    from modules import verb_policy
    from modules.loop import command_surface

    assert verb_policy.HEADLESS_UNSAFE_VERBS is verb_policy._HEADLESS_UNSAFE_VERBS
    reason = verb_policy.headless_unsafe_reason("evilwinrm")
    assert reason == verb_policy.headless_hint("evilwinrm") and reason
    assert verb_policy.headless_unsafe_reason("lazynmap") == ""
    decision = command_surface.resolve_command("evilwinrm -i 10.0.0.5", "lazyown")
    assert decision.ok is False and "headless" in decision.blocked.lower() or "evil" in decision.blocked.lower()
