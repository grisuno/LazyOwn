"""auto_pwn resume, per-target state and dry-run modes."""

from __future__ import annotations

import json

from modules import autonomous_exploit_engine as engine_module
from modules.autonomous_exploit_engine import (
    AutonomousExploitEngine,
    ExploitCandidate,
    ExploitResult,
    TargetProfile,
)


def _candidate() -> ExploitCandidate:
    return ExploitCandidate(
        service="ftp",
        product="vsftpd",
        version="2.3.4",
        cve_id="CVE-2011-2523",
        exploit_path="/opt/exploit.py",
        confidence=0.9,
        strategy="backdoor",
        family="ftp",
    )


class _FakeEngine:
    def __init__(self, profile: TargetProfile, candidates: list[ExploitCandidate]) -> None:
        self._profile = profile
        self._candidates = candidates
        self._attempted_cves: set[str] = set()
        self._attempted_by: dict[str, set[str]] = {}
        self._shelled_targets: set[str] = set()
        self._state_lock = __import__("threading").Lock()
        self.executed: list[str] = []
        self.saved: dict = {}
        self._cfg = {
            "auto_pwn_foothold_cap": 5,
            "auto_pwn_breaker_timeouts": 2,
            "auto_pwn_run_deadline_sec": 0,
        }

    def refresh_payload_config(self) -> None:
        return None

    def enable_stealth(self, _stealth: str) -> None:
        return None

    def _apply_stealth_delay(self) -> None:
        return None

    def _cfg_int(self, key: str, fallback: int, minimum: int = 0, maximum=None) -> int:
        return int(self._cfg.get(key, fallback))

    def _cfg_float(self, key: str, fallback: float, minimum: float = 0.0, maximum=None) -> float:
        return float(self._cfg.get(key, fallback))

    def profile(self, _target: str) -> TargetProfile:
        return self._profile

    def scan_vulnerabilities(self, _profile: TargetProfile) -> list[dict]:
        return []

    def rank_exploits(self, _profile: TargetProfile) -> list[ExploitCandidate]:
        return list(self._candidates)

    def _target_attempted(self, target: str) -> set[str]:
        return self._attempted_by.setdefault(str(target), set())

    def _load_checkpoint(self, _target: str) -> dict:
        return {}

    def _save_checkpoint(self, _target: str, payload: dict) -> None:
        self.saved = payload

    def execute_candidate(self, candidate: ExploitCandidate, _profile: TargetProfile) -> ExploitResult:
        self.executed.append(candidate.cve_id or candidate.strategy)
        return ExploitResult(
            candidate=candidate,
            success=True,
            output="uid=0(root)",
            shell_obtained=True,
            session_id="sess1",
            outcome="shell",
            evidence="uid=0(root)",
        )


def _patch(monkeypatch, tmp_path, attempted: set[str] | None = None) -> _FakeEngine:
    profile = TargetProfile(ip="10.0.0.9", open_ports=(21,), services=({"port": "21", "name": "ftp"},))
    fake = _FakeEngine(profile, [_candidate()])
    if attempted:
        fake._attempted_by["10.0.0.9"] = set(attempted)
    monkeypatch.setattr(engine_module, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(AutonomousExploitEngine, "get_instance", classmethod(lambda cls: fake))
    return fake


def test_resume_skips_attempted_cve(monkeypatch, tmp_path):
    fake = _patch(monkeypatch, tmp_path, attempted={"CVE-2011-2523"})
    result = AutonomousExploitEngine.full_auto_pwn("10.0.0.9", resume=True)
    assert fake.executed == []
    assert result["shell_obtained"] is False


def test_fresh_run_without_resume_attempts_the_cve(monkeypatch, tmp_path):
    fake = _patch(monkeypatch, tmp_path, attempted={"CVE-2011-2523"})
    result = AutonomousExploitEngine.full_auto_pwn("10.0.0.9", resume=False)
    assert fake.executed == ["CVE-2011-2523"]
    assert result["shell_obtained"] is True


def test_dry_run_returns_plan_without_executing(monkeypatch, tmp_path):
    fake = _patch(monkeypatch, tmp_path)
    result = AutonomousExploitEngine.full_auto_pwn("10.0.0.9", dry_run=True)
    assert fake.executed == []
    assert result["dry_run"] is True
    assert result["plan"][0]["cve"] == "CVE-2011-2523"


def test_checkpoint_is_written(monkeypatch, tmp_path):
    fake = _patch(monkeypatch, tmp_path)
    AutonomousExploitEngine.full_auto_pwn("10.0.0.9", resume=False)
    assert fake.saved["target"] == "10.0.0.9"
    assert "CVE-2011-2523" in fake.saved["attempted_cves"]
    assert fake.saved["completed"] is True


def test_checkpoint_file_round_trips(monkeypatch, tmp_path):
    monkeypatch.setattr(engine_module, "SESSIONS_DIR", tmp_path)
    engine = object.__new__(AutonomousExploitEngine)
    engine._save_checkpoint("10.0.0.9", {"target": "10.0.0.9", "attempted_cves": ["CVE-1"], "completed": True})
    path = tmp_path / "auto_pwn_checkpoint_10.0.0.9.json"
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))["attempted_cves"] == ["CVE-1"]
    assert engine._load_checkpoint("10.0.0.9")["completed"] is True


def test_two_targets_do_not_share_attempted_state():
    import threading

    engine = object.__new__(AutonomousExploitEngine)
    engine._attempted_by_target = {}
    engine._state_lock = threading.Lock()
    first = engine._target_attempted("10.0.0.1")
    second = engine._target_attempted("10.0.0.2")
    first.add("CVE-X")
    assert "CVE-X" not in second


def test_corrupt_checkpoint_is_moved_aside(monkeypatch, tmp_path):
    monkeypatch.setattr(engine_module, "SESSIONS_DIR", tmp_path)
    engine = object.__new__(AutonomousExploitEngine)
    path = tmp_path / "auto_pwn_checkpoint_10.0.0.9.json"
    path.write_text("{not json", encoding="utf-8")
    assert engine._load_checkpoint("10.0.0.9") == {}
    assert not path.exists()
    assert list(tmp_path.glob("auto_pwn_checkpoint_10.0.0.9.json.corrupt-*"))


def test_missing_checkpoint_is_silent(monkeypatch, tmp_path):
    monkeypatch.setattr(engine_module, "SESSIONS_DIR", tmp_path)
    engine = object.__new__(AutonomousExploitEngine)
    assert engine._load_checkpoint("10.0.0.9") == {}
    assert list(tmp_path.glob("auto_pwn_checkpoint_*")) == []

def test_completed_checkpoint_starts_fresh_and_attempts_all_vectors(monkeypatch, tmp_path):
    """A completed prior run must not hide the next run's ranked vectors."""
    profile = TargetProfile(ip="10.0.0.9", open_ports=(445,), services=({"port": "445", "name": "smb"},))
    candidates = [
        ExploitCandidate(service="smb", product="smb", version="0", strategy="scan_first", confidence=0.9),
        ExploitCandidate(
            service="smb",
            product="smb",
            version="1",
            cve_id="CVE-2011-2523",
            exploit_path="/opt/a.py",
            confidence=0.8,
            strategy="vector_a",
        ),
        ExploitCandidate(
            service="smb",
            product="smb",
            version="2",
            cve_id="CVE-2011-2523",
            exploit_path="/opt/b.py",
            confidence=0.7,
            strategy="vector_b",
        ),
    ]
    fake = _FakeEngine(profile, candidates)
    fake._bounded_execute = lambda candidate, prof, timeout=None: fake.execute_candidate(candidate, prof)
    fake._load_checkpoint = lambda _target: {
        "target": "10.0.0.9",
        "attempted_cves": ["CVE-2011-2523"],
        "completed": True,
    }
    monkeypatch.setattr(engine_module, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(AutonomousExploitEngine, "get_instance", classmethod(lambda cls: fake))

    result = AutonomousExploitEngine.full_auto_pwn("10.0.0.9", cover_all=True, resume=True)

    assert result["error"] == ""
    assert fake.executed == ["scan_first", "CVE-2011-2523", "CVE-2011-2523"]
    assert result["fresh_after_completed_checkpoint"] is True
    assert result["resumed_skips"] == 0
