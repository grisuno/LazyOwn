"""Emulation selector: proposes the loop verb only when a technique is ready."""

from __future__ import annotations

from types import SimpleNamespace

import modules.emulation.facade as facade
from modules.selection.base import SelectionContext
from modules.selection.emulation import EmulationSelector


class _StubService:
    def __init__(self, candidates: list[SimpleNamespace], enabled: bool = True, auto_queue: bool = True) -> None:
        self._candidates = candidates
        self._config = {"enabled": enabled, "auto_queue": auto_queue, "risk_ceiling": "medium"}

    def config(self) -> dict:
        return self._config

    def risk_allowed(self, risk: str) -> bool:
        return risk in ("low", "medium")

    def next_candidates(self, target: str, max_candidates: int = 5):
        return SimpleNamespace(candidates=self._candidates[:max_candidates], rationale="stub")


def _candidate(tid: str, risk: str = "low") -> SimpleNamespace:
    return SimpleNamespace(technique_id=tid, name=f"name-{tid}", tactic="discovery", risk=risk)


def _ctx(phase: str = "postexp", target: str = "10.0.0.5") -> SelectionContext:
    return SelectionContext(target=target, phase=phase)


def test_proposes_emulation_step_when_candidate_ready(monkeypatch) -> None:
    monkeypatch.setattr(facade, "get_service", lambda: _StubService([_candidate("T1046")]))
    decision = EmulationSelector().propose(_ctx())
    assert decision is not None
    assert decision.command == "emulation_step 10.0.0.5"
    assert decision.mitre == "T1046"
    assert decision.source == "emulation"


def test_abstains_before_foothold_phase(monkeypatch) -> None:
    monkeypatch.setattr(facade, "get_service", lambda: _StubService([_candidate("T1046")]))
    assert EmulationSelector().propose(_ctx(phase="recon")) is None


def test_abstains_when_disabled(monkeypatch) -> None:
    monkeypatch.setattr(facade, "get_service", lambda: _StubService([_candidate("T1046")], enabled=False))
    assert EmulationSelector().propose(_ctx()) is None


def test_abstains_without_candidates(monkeypatch) -> None:
    monkeypatch.setattr(facade, "get_service", lambda: _StubService([]))
    assert EmulationSelector().propose(_ctx()) is None


def test_abstains_when_only_high_risk(monkeypatch) -> None:
    monkeypatch.setattr(facade, "get_service", lambda: _StubService([_candidate("T1486", "high")]))
    assert EmulationSelector().propose(_ctx()) is None


def test_respects_excluded_commands(monkeypatch) -> None:
    monkeypatch.setattr(facade, "get_service", lambda: _StubService([_candidate("T1046")]))
    ctx = SelectionContext(target="10.0.0.5", phase="postexp", exclude=frozenset({"emulation_step 10.0.0.5"}))
    assert EmulationSelector().propose(ctx) is None


def test_auto_pwn_post_foothold_step_delegates_to_facade(monkeypatch) -> None:
    from cli.commands.pwn import PwnCommandSet

    calls: list[dict] = []

    class _Service:
        def config(self) -> dict:
            return {"enabled": True}

        def step(self, target: str, **kwargs):
            calls.append({"target": target, **kwargs})
            return {"status": "executed", "technique": "T1046", "name": "Network Service Scan"}

    monkeypatch.setattr(facade, "get_service", lambda: _Service())
    PwnCommandSet()._emulation_after_foothold("10.0.0.5")
    assert calls and calls[0]["target"] == "10.0.0.5"
    assert callable(calls[0]["executor"])


def test_auto_pwn_post_foothold_respects_disabled(monkeypatch) -> None:
    from cli.commands.pwn import PwnCommandSet

    calls: list[str] = []

    class _Service:
        def config(self) -> dict:
            return {"enabled": False}

        def step(self, target: str, **kwargs):
            calls.append(target)
            return {}

    monkeypatch.setattr(facade, "get_service", lambda: _Service())
    PwnCommandSet()._emulation_after_foothold("10.0.0.5")
    assert calls == []


def test_playbook_emulation_kind_lowers_to_chain_step() -> None:
    from modules.apt_playbooks import ACTION_KINDS, PlaybookAction
    from modules.playbook_chain import _action_to_step

    assert "emulation" in ACTION_KINDS
    step = _action_to_step(PlaybookAction(kind="emulation", name="post-foothold"), "recon", 0)
    assert step is not None
    assert step.run == "emulation_step {target}"
