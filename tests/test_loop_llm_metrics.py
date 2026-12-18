"""Local LLM runtime metrics and scheduler contracts."""

from __future__ import annotations

import threading

import pytest

from modules.loop import llm_metrics, llm_scheduler


def test_metrics_record_summary_and_reset():
    llm_metrics.reset()
    assert llm_metrics.record(
        task_id="t1",
        lane="worker",
        member="local",
        model="llamacpp:local-model",
        ok=True,
        elapsed_ms=250,
        prompt_tokens=100,
        output_tokens=20,
        attempts=1,
    )
    llm_metrics.record(
        task_id="t1",
        member="local",
        model="llamacpp:local-model",
        ok=False,
        elapsed_ms=50,
        prompt_tokens=40,
        output_tokens=0,
        attempts=2,
        fallback=True,
        error="empty reply",
    )
    report = llm_metrics.summary(task_id="t1")
    totals = report["totals"]
    assert totals["calls"] == 2
    assert totals["ok"] == 1
    assert totals["failed"] == 1
    assert totals["avg_ms"] == 150.0
    assert totals["prompt_tokens"] == 140
    assert totals["fallback"] == 1
    row = report["by_member"][0]
    assert row["member"] == "local"
    assert row["calls"] == 2
    assert llm_metrics.reset("t1") == 2


def test_scheduler_orders_priority_and_fifo():
    scheduler = llm_scheduler.PriorityScheduler(slots=1)
    order: list[str] = []
    release = threading.Event()
    ready = threading.Event()

    def first():
        with scheduler.acquire("worker", timeout=2, label="first"):
            order.append("first")
            ready.set()
            release.wait(2)

    def waiting(priority, label):
        ready.wait(2)
        with scheduler.acquire(priority, timeout=2, label=label):
            order.append(label)

    threads = [threading.Thread(target=first)]
    threads[0].start()
    ready.wait(2)
    t_low = threading.Thread(target=waiting, args=("background", "low"))
    t_high = threading.Thread(target=waiting, args=("operator", "high"))
    t_low.start()
    t_high.start()
    # Let both waiters enqueue before the release.
    import time

    time.sleep(0.1)
    release.set()
    for thread in (*threads, t_low, t_high):
        thread.join(3)
    assert order == ["first", "high", "low"]
    assert scheduler.stats()["acquired"] == 3


def test_scheduler_timeout_and_reset():
    scheduler = llm_scheduler.PriorityScheduler(slots=1)
    with scheduler.acquire("operator", timeout=1):
        with pytest.raises(TimeoutError):
            with scheduler.acquire("worker", timeout=0.05):
                pass
    assert llm_scheduler.resolve_priority("planner") < llm_scheduler.resolve_priority("background")
    assert llm_scheduler.resolve_priority("unknown") == llm_scheduler.DEFAULT_PRIORITY
    llm_scheduler.reset_scheduler(scheduler)
    assert llm_scheduler.summary()["slots"] == 1
    llm_scheduler.reset_scheduler()
