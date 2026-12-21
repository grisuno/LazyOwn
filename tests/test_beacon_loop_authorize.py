"""Beacon loop plans pass the same authorization gate as chain steps."""

from __future__ import annotations

from modules.beacon_loop import filter_authorized


def test_none_authorizer_fails_closed():
    approved, refusals = filter_authorized(["id", "uname -a"], None)
    assert approved == []
    assert len(refusals) == 2
    assert all("authorization unavailable" in reason for _command, reason in refusals)


def test_refused_commands_are_dropped_and_reported():
    def _authorize(command: str) -> str:
        return "scope denied: 10.9.9.9" if "10.9.9.9" in command else ""

    approved, refusals = filter_authorized(["curl http://10.9.9.9/x", "id"], _authorize)
    assert approved == ["id"]
    assert refusals == [("curl http://10.9.9.9/x", "scope denied: 10.9.9.9")]


def test_authorization_error_fails_closed():
    def _broken(_command: str) -> str:
        raise RuntimeError("policy store unreadable")

    approved, refusals = filter_authorized(["id"], _broken)
    assert approved == []
    assert refusals and refusals[0][0] == "id"
    assert "authorization unavailable" in refusals[0][1]
