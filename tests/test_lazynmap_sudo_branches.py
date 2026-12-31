"""LazyNmap sudo branches: unattended degrade vs interactive prompt.

Regression pin: an unattended loop without passwordless sudo used to
abort with exit 3, which broke the auto_pwn terminal fallback. It now
degrades to an unprivileged TCP connect scan. The interactive branch
still prompts (and fails closed when sudo authentication is denied).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "modules" / "lazynmap.sh"


def _fake_bin(tmp_path: Path) -> Path:
    """Build a PATH dir with failing sudo, silent gum and a failing nmap."""
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    for name, body in (
        ("sudo", "#!/bin/sh\nexit 1\n"),
        ("gum", "#!/bin/sh\nexit 0\n"),
        ("nmap", "#!/bin/sh\nexit 1\n"),
        ("chown", "#!/bin/sh\nexit 0\n"),
        ("chmod", "#!/bin/sh\nexit 0\n"),
        ("wget", "#!/bin/sh\nexit 1\n"),
        ("xsltproc", "#!/bin/sh\nexit 1\n"),
        ("searchsploit", "#!/bin/sh\nexit 1\n"),
    ):
        path = fake / name
        path.write_text(body)
        path.chmod(0o755)
    return fake


def _run_script(tmp_path: Path, extra_env: dict[str, str]) -> subprocess.CompletedProcess:
    fake = _fake_bin(tmp_path)
    sessions = tmp_path / "sessions"
    (sessions / "temp_uploads").mkdir(parents=True, exist_ok=True)
    (sessions / "nmap-bootstrap.xsl").write_text("xsl")
    env = {
        **os.environ,
        "PATH": f"{fake}:{os.environ.get('PATH', '')}",
        **extra_env,
    }
    return subprocess.run(
        ["bash", str(_SCRIPT), "-t", "127.0.0.1"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


def test_autonomous_mode_degrades_without_passwordless_sudo(tmp_path):
    """Unattended runs degrade to an unprivileged scan instead of aborting.

    Skipped as root: the script (correctly) skips its sudo branch when
    already privileged, so the degraded-mode contract is unreachable.
    """
    if os.getuid() == 0:
        pytest.skip("sudo branch requires a non-root caller (root needs no sudo)")
    proc = _run_script(tmp_path, {"LAZYOWN_AUTONOMOUS": "1"})
    combined = proc.stdout + proc.stderr
    assert proc.returncode != 3
    assert "degrading to unprivileged" in combined
    assert "Aborting" not in combined


@pytest.mark.skipif(os.getuid() == 0, reason="sudo branch requires a non-root caller (root needs no sudo)")
def test_interactive_mode_keeps_the_sudo_prompt_path(tmp_path):
    """Without the autonomous flag the script tries the password flow."""
    proc = _run_script(tmp_path, {"LAZYOWN_AUTONOMOUS": "0"})
    assert proc.returncode != 0
    assert "unattended loop" not in proc.stdout + proc.stderr
