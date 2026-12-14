"""Contract tests for the feed action selector."""

from __future__ import annotations

from modules.atomic_exploit.parser import ExploitCommand, ExploitSpec
from modules.selection.base import SelectionContext
from modules.selection.feed import FeedSelector


def _spec(spec_id: str, *, probe_only: bool = False, confidence: float = 0.8) -> ExploitSpec:
    return ExploitSpec(
        id=spec_id,
        cve="CVE-2021-44228",
        title="t",
        confidence=confidence,
        services=["http"],
        products=["log4j"],
        commands=[ExploitCommand(run="echo hi", timeout=30)],
        probe_only=probe_only,
        source="feed:nuclei",
    )


def _ctx(**kwargs) -> SelectionContext:
    base = {"target": "10.0.0.5", "phase": "exploit", "services": ("http",)}
    base.update(kwargs)
    return SelectionContext(**base)


class TestFeedSelector:
    def test_proposes_runnable_stock(self, monkeypatch) -> None:
        from modules.lazy_feeds import stock

        monkeypatch.setattr(stock, "stock_specs", lambda services=None, limit=60: {"feed_nuclei_x": _spec("feed_nuclei_x")})
        decision = FeedSelector().propose(_ctx())
        assert decision is not None
        assert decision.command == "atomic_exploit run --id feed_nuclei_x --rhost 10.0.0.5"
        assert decision.priority == 4

    def test_proposes_staging_for_review_stock(self, monkeypatch) -> None:
        from modules.lazy_feeds import stock

        monkeypatch.setattr(
            stock, "stock_specs", lambda services=None, limit=60: {"feed_poc_x": _spec("feed_poc_x", probe_only=True)}
        )
        decision = FeedSelector().propose(_ctx(phase="enum"))
        assert decision is not None
        assert decision.command == "lazyfeed stage feed_poc_x --run"
        assert decision.priority == 6

    def test_abstains_without_target(self, monkeypatch) -> None:
        from modules.lazy_feeds import stock

        monkeypatch.setattr(stock, "stock_specs", lambda services=None, limit=60: {"feed_nuclei_x": _spec("feed_nuclei_x")})
        assert FeedSelector().propose(_ctx(target="")) is None

    def test_abstains_outside_phases(self, monkeypatch) -> None:
        from modules.lazy_feeds import stock

        monkeypatch.setattr(stock, "stock_specs", lambda services=None, limit=60: {"feed_nuclei_x": _spec("feed_nuclei_x")})
        assert FeedSelector().propose(_ctx(phase="c2")) is None

    def test_abstains_when_stock_empty(self, monkeypatch) -> None:
        from modules.lazy_feeds import stock

        monkeypatch.setattr(stock, "stock_specs", lambda services=None, limit=60: {})
        assert FeedSelector().propose(_ctx()) is None

    def test_abstains_when_already_excluded(self, monkeypatch) -> None:
        from modules.lazy_feeds import stock

        monkeypatch.setattr(stock, "stock_specs", lambda services=None, limit=60: {"feed_nuclei_x": _spec("feed_nuclei_x")})
        ctx = _ctx(exclude=frozenset({"atomic_exploit run --id feed_nuclei_x --rhost 10.0.0.5"}))
        assert FeedSelector().propose(ctx) is None

    def test_review_stock_abstains_in_exploit_phase(self, monkeypatch) -> None:
        from modules.lazy_feeds import stock

        monkeypatch.setattr(
            stock, "stock_specs", lambda services=None, limit=60: {"feed_poc_x": _spec("feed_poc_x", probe_only=True)}
        )
        assert FeedSelector().propose(_ctx(phase="exploit")) is None
