"""auto_pwn refuses an out-of-scope target before it touches it."""

from __future__ import annotations

from modules.autonomous_exploit_engine import AutonomousExploitEngine


class _FakeEngine:
    def __init__(self) -> None:
        self._attempted_cves: set[str] = set()
        self.profile_called = False

    def refresh_payload_config(self) -> None:
        return None

    def enable_stealth(self, _stealth: str) -> None:
        return None

    def profile(self, _target: str):
        self.profile_called = True
        raise AssertionError("profile must not run for a refused target")


def _patch_engine(monkeypatch) -> _FakeEngine:
    fake = _FakeEngine()
    monkeypatch.setattr(AutonomousExploitEngine, "get_instance", classmethod(lambda cls: fake))
    return fake


def test_refused_target_never_profiles(monkeypatch):
    fake = _patch_engine(monkeypatch)
    result = AutonomousExploitEngine.full_auto_pwn(
        "10.9.9.9",
        authorize=lambda _target: "scope denied: 10.9.9.9",
    )
    assert fake.profile_called is False
    assert result["error"].startswith("authorization refused")
    assert result["exploit_results"] == []
    assert result["shell_obtained"] is False


def test_authorization_error_fails_closed(monkeypatch):
    fake = _patch_engine(monkeypatch)

    def _broken(_target: str) -> str:
        raise RuntimeError("policy store unreadable")

    result = AutonomousExploitEngine.full_auto_pwn("10.9.9.9", authorize=_broken)
    assert fake.profile_called is False
    assert "authorization refused" in result["error"]
    assert "authorization unavailable" in result["error"]
