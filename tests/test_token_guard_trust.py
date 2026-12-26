"""token_guard must preserve policy verdicts when model_trust fails."""

from __future__ import annotations

import modules.lazy_loop as loop


class _Policy:
    def __init__(self, action: str) -> None:
        self.action = action

    def guard(self, task_id, ledger, intent_id: int = 0) -> dict:
        return {"ok": self.action == "continue", "action": self.action, "reason": "spent", "used": {}, "limits": {}}


def test_model_trust_failure_keeps_deterministic_only(monkeypatch):
    monkeypatch.setattr(loop, "_TOKEN_POLICY", _Policy("deterministic_only"))

    def _boom(verdict):
        raise RuntimeError("trust unavailable")

    monkeypatch.setattr("modules.model_trust.adjust_token_verdict", _boom)
    verdict = loop.token_guard("t1")
    assert verdict["action"] == "deterministic_only"
    assert verdict["reason"] == "spent"


def test_model_trust_failure_keeps_wrapup(monkeypatch):
    monkeypatch.setattr(loop, "_TOKEN_POLICY", _Policy("wrapup"))
    monkeypatch.setattr(
        "modules.model_trust.adjust_token_verdict",
        lambda verdict: (_ for _ in ()).throw(RuntimeError("trust unavailable")),
    )
    assert loop.token_guard("t1")["action"] == "wrapup"


def test_model_trust_failure_after_guard_failure_stays_continue(monkeypatch):
    class _Raising:
        def guard(self, task_id, ledger, intent_id: int = 0):
            raise RuntimeError("guard unavailable")

    monkeypatch.setattr(loop, "_TOKEN_POLICY", _Raising())
    verdict = loop.token_guard("t1")
    assert verdict["ok"] is True and verdict["action"] == "continue"
