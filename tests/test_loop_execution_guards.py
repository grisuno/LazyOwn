"""Poll-loop and failure-loop detector contracts."""

from __future__ import annotations

from modules.loop.execution_guards import ExecutionGuards, FailLoopDetector, PollLoopDetector, classify_command


def test_command_classification_separates_sleep_poll_write_and_unknown():
    assert classify_command("sleep 5") == "sleep"
    assert classify_command("curl -s http://10.0.0.5/") == "poll"
    assert classify_command("curl -X POST -d 'a=1' http://10.0.0.5/") == "mutate"
    assert classify_command("nmap -sT 10.0.0.5 > out.txt") == "mutate"
    assert classify_command("echo hi") == "unknown"


def test_identical_polls_with_sleep_trip_after_three():
    guard = PollLoopDetector(repeat=3)
    assert guard.observe("curl -s http://10.0.0.5/", "same") is None
    assert guard.observe("sleep 5", "") is None
    assert guard.observe("curl -s http://10.0.0.5/", "same") is None
    assert guard.observe("sleep 5", "") is None
    event = guard.observe("curl -s http://10.0.0.5/", "same")
    assert event and event["reason"] == "poll-loop" and event["count"] == 3


def test_poll_without_sleep_or_with_changed_response_does_not_trip():
    guard = PollLoopDetector(repeat=3)
    for _ in range(5):
        assert guard.observe("curl -s http://10.0.0.5/", "same") is None
    changed = PollLoopDetector(repeat=3)
    for output in ("one", "two", "three"):
        assert changed.observe("sleep 1; curl -s http://10.0.0.5/", output) is None


def test_write_resets_the_poll_streak():
    guard = PollLoopDetector(repeat=3)
    guard.observe("curl -s http://10.0.0.5/", "same")
    guard.observe("sleep 1", "")
    guard.observe("curl -X POST http://10.0.0.5/", "ok")
    assert guard.observe("curl -s http://10.0.0.5/", "same") is None
    guard.observe("sleep 1", "")
    assert guard.observe("curl -s http://10.0.0.5/", "same") is None


def test_fail_loop_trips_on_same_error_and_resets_on_success():
    guard = FailLoopDetector(repeat=3)
    assert guard.observe("Bash", {"command": "nmap bad"}, "could not resolve", True) is None
    assert guard.observe("Bash", {"command": "nmap bad"}, "could not resolve", True) is None
    event = guard.observe("Bash", {"command": "nmap bad"}, "could not resolve", True)
    assert event and event["reason"] == "fail-loop" and event["count"] == 3
    assert guard.observe("Bash", {"command": "nmap bad"}, "could not resolve", True) is None
    assert guard.observe("Bash", {"command": "nmap bad"}, "open 22", False) is None


def test_execution_guards_from_config_can_be_disabled(monkeypatch):
    import modules.orchestrator_config as oc

    monkeypatch.setattr(oc, "loop_intel_config", lambda name: {"enabled": False})
    guards = ExecutionGuards.from_config()
    for _ in range(5):
        guards.observe_command("sleep 1; curl -s http://10.0.0.5/", "same")
    assert guards.observe_command("sleep 1; curl -s http://10.0.0.5/", "same") is None
