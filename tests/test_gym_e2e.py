"""Real-process gym regression gates.

The deterministic check boots the real headless shell and runs one gym
epoch dry-run, asserting the JSON-only contract and the achieved phases.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LAZYOWN = REPO_ROOT / "lazyown.py"


def _run_headless(command: str, timeout: int = 180) -> tuple[int, dict, str]:
    env = dict(os.environ)
    env["LAZYOWN_AUTO_CRYPTO"] = "0"
    proc = subprocess.run(
        [sys.executable, str(LAZYOWN), "--headless", "--json-output", "-c", command],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        timeout=timeout,
        env=env,
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    parsed: dict = {}
    for line in reversed(lines):
        try:
            parsed = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    return proc.returncode, parsed, proc.stdout


@pytest.mark.integration
def test_gym_epochs_dry_run_headless_e2e() -> None:
    """The real auto_loop shell runs one gym epoch and reports achieved phases."""
    rc, payload, stdout = _run_headless("gym epochs first_blood_smb --n 1 --dry-run")
    assert rc == 0, stdout[-1200:]
    assert payload.get("success") is True, payload
    output = str(payload.get("output", ""))
    assert "epochs=1 gym=first_blood_smb success_rate=1.0" in output
    assert "status=dry-run verdict=achieved success=True" in output
    assert "phases: recon=achieved exploit=achieved report=achieved post=achieved" in output
    assert "report:" in output
    assert "registered [" not in stdout
    assert all(line.startswith("{") for line in stdout.splitlines() if line.strip())
