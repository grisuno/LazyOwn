"""Weak proposals keep their small absolute weight instead of peaking to 1.0."""

from __future__ import annotations

from cli.recommendation import (
    KIND_COMMAND,
    CategoryResolver,
    EngineWeights,
    Proposal,
    RecommendationContext,
    RecommendationEngine,
)


class _Stub:
    def __init__(self, name: str, proposals: list[Proposal]) -> None:
        self.name = name
        self._proposals = proposals

    def propose(self, ctx: RecommendationContext) -> list[Proposal]:
        return self._proposals


def _ctx() -> RecommendationContext:
    return RecommendationContext(
        target="10.0.0.5",
        payload={},
        recent_commands=[],
        phase="recon",
        limit=5,
    )


def test_single_weak_signal_is_not_inflated_to_one():
    weak = _Stub("graph", [Proposal("weakcmd", KIND_COMMAND, 0.01, "faint signal")])
    weights = EngineWeights(signal_weights={"graph": 0.6})
    recs = RecommendationEngine(
        [weak], resolver=CategoryResolver(loader=lambda _p: {}), weights=weights
    ).recommend(_ctx())
    assert recs
    assert recs[0].action == "weakcmd"
    assert recs[0].score < 0.05


def test_weak_single_signal_does_not_beat_grounded_recon_plan():
    weak = _Stub("graph", [Proposal("tempting", KIND_COMMAND, 0.01, "near")])
    grounded = _Stub("recon", [Proposal("nmap -sV 10.0.0.5", KIND_COMMAND, 1.0, "nmap triggered plan")])
    weights = EngineWeights(signal_weights={"graph": 0.6, "recon": 1.0})
    recs = RecommendationEngine(
        [weak, grounded], resolver=CategoryResolver(loader=lambda _p: {}), weights=weights
    ).recommend(_ctx())
    names = [rec.action for rec in recs]
    assert names[0] == "nmap -sV 10.0.0.5"
    assert next(r.score for r in recs if r.action == "tempting") < 0.01
