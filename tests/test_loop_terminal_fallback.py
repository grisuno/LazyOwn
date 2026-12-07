"""BDD for the terminal auto_pwn fallback on timeout.

Given a task whose round loop reaches its wall clock without a shell,
When the run loop finishes,
Then the deterministic auto_pwn fallback still runs (a slow but working
LLM must never make the engagement end with no foothold attempt).
"""

from __future__ import annotations

from modules.loop import paths as loop_paths


def _engine(tmp_path, monkeypatch):
    import modules.lazy_loop as loop
    from modules.loop import state_db

    monkeypatch.setattr(loop_paths, "STORE_DIR", tmp_path)
    monkeypatch.setattr(loop, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(loop_paths, "store_path", lambda name: tmp_path / name)
    monkeypatch.setattr(state_db, "default_db_path", lambda: tmp_path / "loop_state.db")
    monkeypatch.setattr(loop, "_LEASE_STORE", None)
    from modules.lazy_engine import LazyEngine

    return loop, LazyEngine()


def test_terminal_auto_pwn_runs_after_task_timeout(tmp_path, monkeypatch):
    loop, engine = _engine(tmp_path, monkeypatch)
    task_id = engine.create_task("slow llm timeout")["task_id"]
    state = {"fallback": False}

    monkeypatch.setattr(engine, "_pre_round_gate", lambda task_id: "")
    monkeypatch.setattr(engine, "_sweep_leases", lambda task_id: 0)

    def _round(task_id, round_index, workers, executor):
        engine.store.set_status(task_id, "timeout")
        return {"new_intents": 0, "executed": 0, "results": []}

    monkeypatch.setattr(engine, "_run_round_guarded", _round)
    monkeypatch.setattr(engine, "_engagement_decision", lambda *a, **k: "")
    monkeypatch.setattr(engine, "_goals_met", lambda task_id: False)
    monkeypatch.setattr(engine, "_save_tokens_mode", lambda task_id: False)

    def _fallback(task_id, executor, activity):
        state["fallback"] = True
        return True

    monkeypatch.setattr(engine, "_terminal_autopwn_fallback", _fallback)
    # Keep the wrap-up/export tail from touching a real LLM or archive.
    monkeypatch.setattr(engine, "_wrapup_summary", lambda task_id, reason: "")
    monkeypatch.setattr(engine, "_settle_objectives", lambda task_id: None)
    monkeypatch.setattr(engine, "_veto_blocked_from_audit", lambda task_id: None)
    monkeypatch.setattr(engine, "_write_continuation", lambda task_id, status: None)

    result = engine.run(task_id, max_rounds=1, workers=1, executor=lambda command: "")
    assert state["fallback"] is True
    assert result["status"] == "done"
