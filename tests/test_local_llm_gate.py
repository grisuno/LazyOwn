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


def test_model_gate_calibration_platt_sft_and_script(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path

    from modules.model_gate import apply_platt, calibration_report, evaluate_gate, export_sft, fit_platt

    rows = [
        {
            "id": f"d{index}",
            "confidence": 0.9 if index < 8 else 0.2,
            "success": index < 8,
            "thought": f"t{index}",
            "action": f"a{index}",
        }
        for index in range(10)
    ]
    report = calibration_report(rows, bins=5)
    assert report.samples == 10 and report.positives == 8
    assert 0.0 <= report.ece <= 1.0 and 0.0 <= report.brier <= 1.0
    model = fit_platt(rows)
    assert model["a"] >= 0.0
    assert apply_platt(0.9, model) > apply_platt(0.1, model)
    assert evaluate_gate(report, min_samples=20)["ok"] is False
    assert evaluate_gate(report, min_samples=5, max_ece=1.0, max_brier=1.0)["ok"] is True
    manifest = export_sft(rows, tmp_path / "sft", val_ratio=0.2, seed=7)
    assert (manifest["train"] + manifest["val"]) == 8
    assert manifest["val"] >= 1 and manifest["train"] >= 1
    first = (tmp_path / "sft" / "train.jsonl").read_text(encoding="utf-8")
    second = export_sft(rows, tmp_path / "sft2", val_ratio=0.2, seed=7)
    assert second["train"] == manifest["train"]
    assert (tmp_path / "sft2" / "train.jsonl").read_text(encoding="utf-8") == first

    decisions = tmp_path / "decisions.jsonl"
    decisions.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    script = Path(__file__).resolve().parent.parent / "scripts" / "model_gate.py"
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "check",
            "--decisions",
            str(decisions),
            "--out",
            str(tmp_path / "gate.json"),
            "--min-samples",
            "5",
            "--max-ece",
            "1",
            "--max-brier",
            "1",
        ],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parent.parent,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads((tmp_path / "gate.json").read_text(encoding="utf-8"))
    assert payload["ok"] is True and payload["calibration"]["samples"] == 10
