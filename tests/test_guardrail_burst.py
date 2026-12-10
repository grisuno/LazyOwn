from modules import lazy_runner
from modules.loop_guardrails import (
    DetectionPressureBudget,
    SprayBurstLimiter,
    is_spray_command,
)


def test_is_spray_command():
    assert is_spray_command("hydra -l admin -P rockyou.txt ssh://10.0.0.5")
    assert is_spray_command("netexec smb 10.0.0.5 -u users -p passwords --continue-on-success")
    assert is_spray_command("custom password spray helper")
    assert not is_spray_command("nmap -sV 10.0.0.5")
    assert not is_spray_command("")


def test_spray_limiter_window():
    limiter = SprayBurstLimiter(max_attempts=2, window_sec=60)
    key = limiter.key_for("hydra 10.0.0.5")
    assert key == "10.0.0.5"
    assert limiter.check(key, now=0)[0] == "allow"
    limiter.record(key, now=0)
    assert limiter.check(key, now=1)[0] == "allow"
    limiter.record(key, now=1)
    decision, wait = limiter.check(key, now=2)
    assert decision == "throttle"
    assert wait == 58
    assert limiter.check(key, now=61)[0] == "allow"


def test_spray_limiter_check_and_record_is_atomic():
    limiter = SprayBurstLimiter(max_attempts=2, window_sec=60)
    key = "10.0.0.5"
    assert limiter.check_and_record(key, now=0)[0] == "allow"
    assert limiter.check_and_record(key, now=1)[0] == "allow"
    assert limiter.check_and_record(key, now=2)[0] == "throttle"
    assert limiter.check_and_record(key, now=61)[0] == "allow"
    limiter.note_lockout(key)
    assert limiter.check_and_record(key, now=62) == ("deny", 0)


def test_spray_limiter_check_and_record_never_exceeds_cap():
    import threading

    limiter = SprayBurstLimiter(max_attempts=3, window_sec=600)
    allowed: list[bool] = []
    barrier = threading.Barrier(8)

    def attempt():
        barrier.wait()
        allowed.append(limiter.check_and_record("10.0.0.7")[0] == "allow")

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(allowed) == 3


def test_spray_limiter_lockout_and_reset():
    limiter = SprayBurstLimiter()
    limiter.note_lockout("10.0.0.5")
    assert limiter.is_locked("10.0.0.5")
    assert limiter.check("10.0.0.5")[0] == "deny"
    limiter.reset()
    assert not limiter.is_locked("10.0.0.5")
    assert limiter.check("10.0.0.5")[0] == "allow"


def test_detection_pressure_budget():
    budget = DetectionPressureBudget(1.0)
    assert budget.enabled
    budget.charge(0.4)
    assert not budget.over()
    budget.charge(0.7)
    assert budget.over()
    assert budget.remaining() == 0.0
    budget.reset()
    assert not budget.over()
    disabled = DetectionPressureBudget(0)
    disabled.charge(1.0)
    assert not disabled.over()


def test_spray_guard_and_observe():
    limiter = SprayBurstLimiter(max_attempts=1, window_sec=60)
    lazy_runner.configure_spray_limiter(limiter)
    try:
        allowed, _ = lazy_runner._spray_guard("hydra -l a -P p.txt ssh://10.0.0.9")
        assert allowed is True
        allowed, note = lazy_runner._spray_guard("hydra -l a -P p.txt ssh://10.0.0.9")
        assert allowed is False
        assert "rate limited" in note
        lazy_runner._spray_observe("hydra 10.0.0.9", "account locked out")
        assert limiter.is_locked("10.0.0.9")
        allowed, note = lazy_runner._spray_guard("hydra -l a -P p.txt ssh://10.0.0.9")
        assert allowed is False
        assert "lockout" in note
    finally:
        lazy_runner.configure_spray_limiter(None)
