import ast
import json
from pathlib import Path

import pytest

from modules import loop_audit, replay_harness
from modules.loop import paths


def _write_audit(tmp_path, task="t1"):
    rows = [
        {"ts": 100.0, "task": task, "kind": "run_start", "rounds": 3},
        {
            "ts": 101.0,
            "task": task,
            "kind": "command",
            "command": "nmap 10.0.0.5",
            "ok": True,
            "detection_prob": 0.2,
            "opsec_gate": "allow",
        },
        {
            "ts": 102.0,
            "task": task,
            "kind": "command",
            "command": "secretsdump 10.0.0.5",
            "ok": False,
            "detection_prob": 0.8,
            "opsec_gate": "warn",
        },
        {"ts": 103.0, "task": task, "kind": "verdict", "coverage_pct": 50.0, "confirmed": 1},
        {"ts": 104.0, "task": task, "kind": "run_end", "rounds": 3, "status": "done"},
    ]
    path = tmp_path / f"audit_{task}.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def _write_graph(tmp_path, task="t1"):
    graph = {
        "nodes": [
            {"node_id": 1, "kind": "goal", "state": "done"},
            {"node_id": 2, "kind": "intent", "state": "done"},
            {"node_id": 3, "kind": "intent", "state": "failed"},
            {"node_id": 4, "kind": "finding", "state": "done"},
            {"node_id": 5, "kind": "fact", "state": "done"},
        ],
        "edges": [
            {"src": 2, "dst": 4, "kind": "yields"},
            {"src": 3, "dst": 5, "kind": "yields"},
        ],
    }
    store = tmp_path / "store"
    store.mkdir()
    (store / f"exp_{task}.json").write_text(json.dumps(graph), encoding="utf-8")
    return store


def test_collect_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_audit, "AUDIT_DIR", tmp_path)
    _write_audit(tmp_path)
    store = _write_graph(tmp_path)
    monkeypatch.setattr(replay_harness, "_ledger_tokens", lambda task: 123)
    with paths.store_dir_override(store):
        metrics = replay_harness.collect_metrics("t1", {"hits": 4, "misses": 1})
    data = metrics.to_dict()
    assert data["commands"] == 2
    assert data["commands_ok"] == 1
    assert data["commands_failed"] == 1
    assert data["mean_detection_prob"] == pytest.approx(0.5)
    assert data["opsec"] == {"allow": 1, "warn": 1}
    assert data["intents_total"] == 2
    assert data["intents_exhausted"] == 0
    assert data["decision_quality_mean"] == pytest.approx(0.75)
    assert data["tokens_estimated"] == 123
    assert data["coverage_pct"] == 50.0
    assert data["findings_confirmed"] == 1
    assert data["replay_hits"] == 4
    assert data["replay_misses"] == 1
    assert data["rounds"] == 3
    assert data["duration_sec"] == 4.0


def test_collect_metrics_missing_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_audit, "AUDIT_DIR", tmp_path)
    metrics = replay_harness.collect_metrics("absent")
    assert metrics.task == "absent"
    assert metrics.commands == 0


def test_compare_improvement_direction():
    run = {"commands": 5, "decision_quality_mean": 0.8, "tokens_estimated": 50}
    reference = {"commands": 10, "decision_quality_mean": 0.5, "tokens_estimated": 100}
    result = replay_harness.compare(run, reference)
    assert result["rows"]["commands"]["better"] is True
    assert result["rows"]["decision_quality_mean"]["better"] is True
    assert result["rows"]["tokens_estimated"]["better"] is True
    assert set(result["improved"]) == {"commands", "decision_quality_mean", "tokens_estimated"}


def test_compare_rounds_and_intents_are_lower_is_better():
    run = {"commands": 5, "rounds": 3, "intents_total": 4}
    reference = {"commands": 8, "rounds": 8, "intents_total": 9}
    result = replay_harness.compare(run, reference)
    assert result["rows"]["rounds"]["better"] is True
    assert result["rows"]["intents_total"]["better"] is True


def test_compare_does_not_reward_a_noop_run():
    result = replay_harness.compare({"commands": 0, "rounds": 0}, {"commands": 10, "rounds": 5})
    assert result["improved"] == []
    assert result["rows"]["rounds"]["better"] is None


def test_compare_regression():
    result = replay_harness.compare({"commands": 12}, {"commands": 10})
    assert result["rows"]["commands"]["better"] is False
    assert result["regressed"] == ["commands"]


def test_write_metrics(tmp_path):
    path = replay_harness.write_metrics({"schema": "x", "task": "t"}, tmp_path / "m.json")
    assert json.loads(path.read_text())["task"] == "t"


def test_recorded_index_exact_template_and_overlap():
    rows = [
        replay_harness.RecordedResult("nmap -sV 10.0.0.5", "open 22", ts=10.0),
        replay_harness.RecordedResult("secretsdump -just-dc 10.0.0.5", "hashes", ts=20.0),
    ]
    index = replay_harness.RecordedCommandIndex(rows)
    assert index.match("nmap -sV 10.0.0.5").output == "open 22"
    assert index.match("nmap -sV 10.0.0.9").output == "open 22"
    assert index.match("secretsdump -just-dc 10.0.0.9").output == "hashes"
    assert index.match("gobuster dir -u http://x") is None


def test_recorded_executor_never_executes_and_counts():
    index = replay_harness.RecordedCommandIndex(
        [replay_harness.RecordedResult("id", "uid=0(root)", ts=5.0)]
    )
    executor = replay_harness.RecordedExecutor(index)
    assert executor("id") == "uid=0(root)"
    assert executor("rm -rf /") == replay_harness.RecordedExecutor.MISS_OUTPUT
    stats = executor.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["exact_hits"] == 1
    assert stats["fuzzy_hits"] == 0
    assert executor.simulated_timestamps() == [5.0]


def test_match_kinds_and_fuzzy_policy():
    index = replay_harness.RecordedCommandIndex(
        [
            replay_harness.RecordedResult("nmap -sV 10.0.0.5", "open"),
            replay_harness.RecordedResult("secretsdump -just-dc 10.0.0.5", "hashes"),
        ]
    )
    assert index.match_with_kind("nmap -sV 10.0.0.5")[1] == "exact"
    assert index.match_with_kind("nmap -sV 10.0.0.9")[1] == "template"
    assert index.match_with_kind("nmap -sV --open 10.0.0.5")[1] == "fuzzy"
    assert index.match_with_kind("secretsdump -just-dc-user krbtgt 10.0.0.5")[1] == "miss"


def test_wrap_replay_executor_records_audit(tmp_path):
    from modules.lazy_runner import _wrap_replay_executor

    audit = loop_audit.LoopAudit("t1", path=tmp_path / "audit_t1.jsonl")
    executor = replay_harness.RecordedExecutor(
        replay_harness.RecordedCommandIndex([replay_harness.RecordedResult("id", "uid=0(root)")])
    )
    wrapped = _wrap_replay_executor(executor, audit)
    assert wrapped("id") == "uid=0(root)"
    assert wrapped("rm -rf /") == replay_harness.RecordedExecutor.MISS_OUTPUT
    rows = [json.loads(line) for line in audit.path.read_text().splitlines()]
    commands = [row for row in rows if row.get("kind") == "command"]
    assert [row["command"] for row in commands] == ["id", "rm -rf /"]
    metrics = replay_harness.collect_metrics(
        "t1", executor.stats(), audit_dir=tmp_path, store_dir=tmp_path / "store"
    )
    assert metrics.commands == 2
    assert metrics.commands_ok == 1
    assert metrics.replay_hits == 1
    assert metrics.replay_misses == 1


def test_collect_metrics_explicit_dirs_after_restore(tmp_path, monkeypatch):
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    _write_audit(audit_dir)
    store = _write_graph(tmp_path)
    monkeypatch.setattr(replay_harness, "_ledger_tokens", lambda task: 0)
    metrics = replay_harness.collect_metrics("t1", audit_dir=audit_dir, store_dir=store)
    assert metrics.commands == 2
    assert metrics.intents_total == 2
    assert metrics.duration_sec == 4.0


def test_recorded_executor_strict_raises():
    executor = replay_harness.RecordedExecutor(replay_harness.RecordedCommandIndex(), strict=True)
    with pytest.raises(KeyError):
        executor("anything")


def test_normalize_command():
    text = replay_harness.normalize_command("\x1b[31mnmap   10.1.2.3\x1b[0m")
    assert text == "nmap 10.1.2.3"
    assert replay_harness.normalize_command("nmap 10.1.2.3", target="10.1.2.3") == "nmap {target}"


def test_from_jsonl(tmp_path):
    path = tmp_path / "replay.jsonl"
    path.write_text(
        json.dumps({"command": "id", "output": "root", "ts": 1}) + "\n"
        + json.dumps({"command": "", "output": "ignored"}) + "\n",
        encoding="utf-8",
    )
    index = replay_harness.RecordedCommandIndex.from_jsonl(path)
    assert len(index) == 1
    assert index.match("id").output == "root"


def test_replay_mode_guard():
    assert replay_harness.replay_active() is False
    with replay_harness.replay_mode():
        assert replay_harness.replay_active() is True
        with replay_harness.replay_mode():
            assert replay_harness.replay_active() is True
        assert replay_harness.replay_active() is True
    assert replay_harness.replay_active() is False


def test_store_dir_override_restores(tmp_path):
    original = paths.STORE_DIR
    target = tmp_path / "store"
    with paths.store_dir_override(target) as active:
        assert active == target.resolve()
        assert paths.STORE_DIR == target.resolve()
    assert paths.STORE_DIR == original


def test_audit_dir_override_restores(tmp_path):
    original = loop_audit.AUDIT_DIR
    with replay_harness.audit_dir_override(tmp_path / "audit") as active:
        assert active == tmp_path / "audit"
        assert loop_audit.AUDIT_DIR == tmp_path / "audit"
    assert loop_audit.AUDIT_DIR == original


def test_worker_gating_replay_bypass_is_task_scoped():
    from modules.loop.worker_gating import WorkerGatingMixin

    class Probe(WorkerGatingMixin):
        task_id = "task-probe"

    probe = Probe()
    assert probe._replay_active() is False
    with replay_harness.replay_mode("task-probe"):
        assert probe._replay_active() is True
    with replay_harness.replay_mode("other-task"):
        assert probe._replay_active() is False
    with replay_harness.replay_mode():
        assert probe._replay_active() is True


def test_benchmark_profile_disables_network_stages():
    from modules import orchestrator_config

    profile = orchestrator_config.profile_config("reference-bench")
    stages = profile.get("stages", {})
    for name in ("enrich", "scheduler", "traffic_ingest", "retest", "reporter", "intel_sync", "notify", "ai_bus"):
        assert stages[name]["enabled"] is False
    assert profile["limits"]["workers"] == 1
    assert profile["pacing"]["enabled"] is False
    assert profile["sinks"]["world_model"] is False


def test_policy_similarity():
    recorded = ["nmap -sV 10.0.0.5", "bloodhound 10.0.0.5", "secretsdump 10.0.0.5"]
    identical = replay_harness.policy_similarity(recorded, recorded)
    assert identical["class_overlap"] == 1.0
    assert identical["lcs_ratio"] == 1.0
    assert identical["exact_ratio"] == 1.0
    reordered = replay_harness.policy_similarity(
        ["bloodhound 10.0.0.5", "nmap -sV 10.0.0.5"], recorded
    )
    assert reordered["class_overlap"] == pytest.approx(2 / 3, abs=1e-4)
    assert 0 < reordered["lcs_ratio"] < 1
    unrelated = replay_harness.policy_similarity(["echo hi"], recorded)
    assert unrelated["class_overlap"] == 0.0
    assert unrelated["lcs_ratio"] == 0.0
    assert replay_harness.policy_similarity(recorded, [])["recorded"] == 0


def test_harness_has_no_process_imports():
    source = Path(replay_harness.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    banned = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            banned.update(alias.name for alias in node.names if alias.name.split(".")[0] in {"subprocess", "os"})
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in {"subprocess"}:
                banned.add(node.module)
    assert not banned


def test_compare_does_not_reward_a_failed_run():
    run = {"status": "failed", "commands": 1, "rounds": 0, "intents_total": 0}
    reference = {"status": "done", "commands": 20, "rounds": 8, "intents_total": 9}
    result = replay_harness.compare(run, reference)
    assert result["improved"] == []


def test_compare_rewards_a_successful_cheaper_run():
    run = {"status": "done", "commands": 5, "rounds": 3}
    reference = {"status": "done", "commands": 10, "rounds": 8}
    result = replay_harness.compare(run, reference)
    assert set(result["improved"]) == {"commands", "rounds"}
