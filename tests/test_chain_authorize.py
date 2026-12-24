"""Chain authorization gate: a refused command never reaches the executor."""

from __future__ import annotations

from modules.chain_registry import Chain, ChainStep
from modules.chain_runner import ChainRunner


def _chain(steps: list[ChainStep]) -> Chain:
    return Chain(name="demo", defaults={"target": "127.0.0.1"}, steps=steps)


def test_refused_step_is_blocked_without_execution():
    calls: list[str] = []
    chain = _chain([ChainStep(id="s1", run="curl http://10.9.9.9/x")])
    result = ChainRunner(
        chain,
        executor=lambda command: calls.append(command) or "ok",
        authorize=lambda command: "scope denied: 10.9.9.9",
        retry_backoff=0,
    ).run()
    assert calls == []
    assert result.steps[0].status == "blocked"
    assert "scope denied" in result.steps[0].reason


def test_allowed_step_runs():
    calls: list[str] = []
    chain = _chain([ChainStep(id="s1", run="echo ok")])
    result = ChainRunner(
        chain,
        executor=lambda command: calls.append(command) or "ok",
        authorize=lambda command: "",
        retry_backoff=0,
    ).run()
    assert calls == ["echo ok"]
    assert result.steps[0].status == "ok"


def test_authorization_error_fails_closed():
    calls: list[str] = []
    chain = _chain([ChainStep(id="s1", run="echo ok")])

    def _broken(command: str) -> str:
        raise RuntimeError("policy store unreadable")

    result = ChainRunner(
        chain,
        executor=lambda command: calls.append(command) or "ok",
        authorize=_broken,
        retry_backoff=0,
    ).run()
    assert calls == []
    assert result.steps[0].status == "blocked"
    assert "authorization unavailable" in result.steps[0].reason


def test_fallback_chain_inherits_scope_authorizer():
    calls: list[str] = []
    fallback = Chain(name="fallback_demo", defaults={"target": "127.0.0.1"}, steps=[ChainStep(id="fb1", run="curl http://10.9.9.9/x")])
    primary = Chain(
        name="demo",
        defaults={"target": "127.0.0.1"},
        fallback="fallback_demo",
        steps=[ChainStep(id="s1", run="false")],
    )
    result = ChainRunner(
        primary,
        executor=lambda command: calls.append(command) or (_ for _ in ()).throw(RuntimeError("boom")),
        fallback_loader=lambda name: fallback if name == "fallback_demo" else None,
        authorize=lambda command: "scope denied: 10.9.9.9" if "10.9.9.9" in command else "",
        retry_backoff=0,
    ).run()
    assert result.fallback_used == "fallback_demo"
    assert calls == ["false"]
    assert any(step.status == "blocked" for step in result.steps)
