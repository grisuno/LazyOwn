"""Emulation facade: one API over operations, planning, coverage, execution.

Pins the DRY/SOLID contract: the CLI, the C2 blueprint and the auto_loop
selector all consume ``EmulationService``, so risk gating, execution and
coverage recording must be implemented exactly once, here.
"""

from __future__ import annotations

from types import SimpleNamespace

from modules.emulation.facade import EmulationService


class _FakePlanner:
    def __init__(self, candidates: list[SimpleNamespace]) -> None:
        self._candidates = candidates

    def plan(self, target: str, max_candidates: int = 10):
        candidates = self._candidates[:max_candidates]
        return SimpleNamespace(
            target=target,
            candidates=candidates,
            chosen=candidates[0] if candidates else None,
            rationale="fake plan",
            facts_observed=["host.found"],
        )


class _FakeExecutor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def emulate(self, target: str, **kwargs):
        self.calls.append({"target": target, **kwargs})
        return {"executed": 1, "shell": False, "staged": "sessions/fake.json"}


class _FakeCoverage:
    def __init__(self) -> None:
        self.added: list[tuple[str, dict]] = []

    def add(self, technique_id: str, **kwargs) -> None:
        self.added.append((technique_id, kwargs))

    def rebuild_from_operations(self) -> int:
        return 0

    def matrix(self) -> str:
        return "matrix"

    def status_by_id(self, technique_id: str):
        return None


def _candidate(tid: str, risk: str) -> SimpleNamespace:
    return SimpleNamespace(technique_id=tid, name=f"name-{tid}", tactic="discovery", risk=risk)


def _service(candidates: list[SimpleNamespace], ceiling: str = "medium"):
    executor = _FakeExecutor()
    coverage = _FakeCoverage()
    service = EmulationService(
        operations=SimpleNamespace(),
        planner=_FakePlanner(candidates),
        coverage=coverage,
        executor=executor,
        config={"risk_ceiling": ceiling, "enabled": True, "auto_queue": True},
    )
    return service, executor, coverage


def test_step_runs_first_candidate_under_ceiling() -> None:
    service, executor, coverage = _service([_candidate("T1046", "low"), _candidate("T1486", "high")])
    result = service.step("10.0.0.5", executor=lambda cmd: "")
    assert result["status"] == "executed"
    assert result["technique"] == "T1046"
    assert executor.calls and executor.calls[0]["techniques"] == ["T1046"]
    assert coverage.added and coverage.added[0][0] == "T1046"


def test_step_skips_high_risk_candidates() -> None:
    service, executor, _ = _service([_candidate("T1486", "high")], ceiling="medium")
    result = service.step("10.0.0.5")
    assert result["status"] == "blocked"
    assert executor.calls == []


def test_step_reports_skipped_without_candidates() -> None:
    service, executor, _ = _service([])
    result = service.step("10.0.0.5")
    assert result["status"] == "skipped"
    assert executor.calls == []


def test_risk_ceiling_high_allows_everything() -> None:
    service, _, _ = _service([], ceiling="high")
    assert service.risk_allowed("high") is True
    service_low, _, _ = _service([], ceiling="low")
    assert service_low.risk_allowed("medium") is False


def test_operation_dir_override_is_honoured(tmp_path, monkeypatch) -> None:
    import modules.orchestrator_config as oc
    from modules.emulation import paths

    monkeypatch.setattr(
        oc,
        "emulation_config",
        lambda: {"operation_dir": str(tmp_path / "ops"), "ttp_state_path": str(tmp_path / "ttp.json")},
    )
    directory = paths.operations_dir(create=True)
    assert directory == tmp_path / "ops" and directory.is_dir()
    assert paths.ttp_state_path() == tmp_path / "ttp.json"


def test_frontier_lives_in_emulation_package() -> None:
    from modules.emulation.frontier import Frontier as NewFrontier
    from modules.planner import Frontier as LegacyFrontier

    assert NewFrontier is LegacyFrontier


def test_requirement_predicates_gate_planner_scores() -> None:
    from modules.emulation.predicates import requirements_from_config
    from modules.planner import _score_step

    reqs = requirements_from_config(
        {"T1021.002": {"all": ["service.found", "credential.valid"], "none": ["honeypot.suspected"]}}
    )
    step = type(
        "Step",
        (),
        {
            "technique_id": "T1021.002",
            "name": "SMB",
            "tactic": "lateral-movement",
            "command": "smbclient -L //x",
            "description": "",
        },
    )()
    assert _score_step(step, ["host.found", "service.found"], reqs).score == 0
    assert _score_step(step, ["host.found", "service.found", "credential.valid"], reqs).score > 0
    assert _score_step(step, ["host.found", "service.found", "credential.valid", "honeypot.suspected"], reqs).score == 0


def test_requirement_any_and_missing_reasons() -> None:
    from modules.emulation.predicates import Requirement

    req = Requirement.from_dict({"any": ["credential.valid", "hash.found"], "none": ["honeypot.suspected"]})
    assert req.evaluate(["hash.found"]) is True
    assert req.evaluate(["host.found"]) is False
    assert "any-of(credential.valid,hash.found)" in req.missing(["host.found"])
    assert req.to_dict() == {"any": ["credential.valid", "hash.found"], "none": ["honeypot.suspected"]}
