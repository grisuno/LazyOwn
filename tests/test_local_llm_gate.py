import threading
import time

import pytest

from modules.local_llm_gate import LocalLlmGate


def test_gate_serialises_threads(tmp_path):
    gate = LocalLlmGate(slots=1, directory=tmp_path)
    order = []
    started = threading.Event()
    release = threading.Event()

    def first():
        with gate.acquire(timeout=2):
            order.append("a-start")
            started.set()
            release.wait(2)
            order.append("a-end")

    def second():
        started.wait(2)
        with gate.acquire(timeout=2):
            order.append("b-start")

    one = threading.Thread(target=first)
    two = threading.Thread(target=second)
    one.start()
    two.start()
    time.sleep(0.1)
    assert order == ["a-start"]
    release.set()
    one.join(2)
    two.join(2)
    assert order == ["a-start", "a-end", "b-start"]


def test_gate_two_slots_allow_parallel(tmp_path):
    gate = LocalLlmGate(slots=2, directory=tmp_path)
    barrier = threading.Barrier(2, timeout=2)

    def hold():
        with gate.acquire(timeout=2):
            barrier.wait()

    threads = [threading.Thread(target=hold) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)
    assert all(not thread.is_alive() for thread in threads)


def test_gate_timeout(tmp_path):
    gate = LocalLlmGate(slots=1, directory=tmp_path)
    with gate.acquire(timeout=1):
        with pytest.raises(TimeoutError):
            with gate.acquire(timeout=0.2):
                pass
