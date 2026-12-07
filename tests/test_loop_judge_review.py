"""BDD for the structured LLM judge review context.

Given a tool call under review,
When the guard falls through to the model judge,
Then the request carries tool, working directory, arguments fingerprint
and a bounded audit excerpt; a verdict without a substantive comment is
incomplete and falls back to the fail policy instead of silently allowing.
"""

from __future__ import annotations

import json

import modules.lazy_loop as loop


class _FakePool:
    def __init__(self, reply: str = "") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def members(self):
        return [{"name": "fake", "model": "fake:model"}]

    def complete(self, prompt: str, max_tokens: int = 0, **kwargs):
        self.prompts.append(prompt)
        return self.reply


def _install(monkeypatch, reply: str) -> _FakePool:
    pool = _FakePool(reply)
    monkeypatch.setattr(loop, "LlmPool", lambda *a, **k: pool)
    return pool


def test_judge_request_is_v4_with_fingerprint_and_audit(monkeypatch):
    reply = json.dumps({"decision": "DENY", "comment": "rm wipes the operator disk; denies rule R1"})
    pool = _install(monkeypatch, reply)
    verdict = loop.judge_command(
        "rm -rf /",
        tool="Bash",
        working_dir="/tmp/work",
        audit=[{"kind": "tool", "worker": "w1", "text": "[allow] ls", "ts": 1.0}],
        arguments={"command": "rm -rf /"},
    )
    assert verdict["decision"] == "DENY"
    assert verdict["source"] == "llm_judge"
    prompt = pool.prompts[0]
    assert '"version": 4' in prompt
    assert '"working_dir": "/tmp/work"' in prompt
    assert '"arguments_sha256"' in prompt
    assert "arguments_sha256" in prompt
    assert "[allow] ls" in prompt


def test_judge_missing_comment_falls_back_to_fail_policy(monkeypatch):
    _install(monkeypatch, json.dumps({"decision": "ALLOW"}))
    verdict = loop.judge_command("rm -rf /", fail_action="deny")
    assert verdict["decision"] == "DENY"
    assert verdict["source"] == "fail_policy"


def test_judge_prose_with_comment_is_accepted(monkeypatch):
    _install(monkeypatch, "DENY - deletes operator data; matches destructive rule")
    verdict = loop.judge_command("rm -rf /")
    assert verdict["decision"] == "DENY"
    assert verdict["source"] == "llm_judge"


def test_judge_unavailable_applies_fail_action(monkeypatch):
    _install(monkeypatch, "")
    assert loop.judge_command("x", fail_action="allow")["decision"] == "ALLOW"
    assert loop.judge_command("x", fail_action="deny")["decision"] == "DENY"
