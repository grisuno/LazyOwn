"""Tests for durable FIFO admission."""

from __future__ import annotations

from modules.loop.admission import AdmissionController


def test_cap_admits_until_full_then_queues():
    controller = AdmissionController(cap=2)
    assert controller.decide("a", active=0)["admitted"] is True
    assert controller.decide("b", active=1)["admitted"] is True
    decision = controller.decide("c", active=2, now_ns=10)
    assert decision["admitted"] is False
    assert controller.next_task() == "c"


def test_zero_cap_always_admits():
    assert AdmissionController(cap=0).decide("a", active=99)["admitted"] is True


def test_queue_is_fifo():
    controller = AdmissionController(cap=1)
    controller.decide("late", active=1, now_ns=20)
    controller.decide("early", active=1, now_ns=10)
    assert controller.next_task() == "early"


def test_reconcile_drops_active_and_keeps_order():
    controller = AdmissionController(cap=1)
    counts = controller.reconcile(["running"], ["queued-a", "queued-b"], now_ns=100)
    assert counts == {"active": 1, "queued": 2}
    assert controller.next_task() == "queued-a"


def test_pop_removes_task():
    controller = AdmissionController(cap=1)
    controller.decide("a", active=1, now_ns=1)
    assert controller.pop("a") is True
    assert controller.next_task() is None
