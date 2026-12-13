"""Contract: tracked catalogue YAML can never be silently gitignored.

The chisel push incident happened because an over-broad pattern in
``.gitignore`` swallowed new YAML while CI could not catch it on a direct
push. This test walks every catalogue directory and fails when
``git check-ignore`` reports one of its YAML files as ignored.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CATALOGUE_DIRS = ("lazyaddons", "chains", "playbooks", "exploits", "gyms")
SUSPICIOUS_PATTERNS = ("lib*", "*.db", "*.exe", "*.elf", "*.macho", "chisel*")


def _git(*args: str) -> subprocess.CompletedProcess:
    """Run one git command in the repository root."""
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def _has_git() -> bool:
    """Return True when the workspace is a usable git checkout."""
    return _git("rev-parse", "--git-dir").returncode == 0


@pytest.mark.skipif(not _has_git(), reason="not a git checkout")
def test_catalogue_yaml_is_never_ignored() -> None:
    """Every YAML under a catalogue directory must be trackable."""
    offenders = []
    for directory in CATALOGUE_DIRS:
        base = ROOT / directory
        if not base.is_dir():
            continue
        for path in base.rglob("*.yaml"):
            rel = str(path.relative_to(ROOT))
            if _git("check-ignore", "-q", rel).returncode == 0:
                offenders.append(rel)
    assert offenders == [], f"catalogue YAML swallowed by .gitignore: {offenders}"


@pytest.mark.skipif(not _has_git(), reason="not a git checkout")
def test_suspicious_patterns_only_hit_expected_paths() -> None:
    """Over-broad patterns may only ignore binary artefacts, never sources.

    ``lib*`` is the canonical example: it is meant for vendored shared
    objects, but as a bare glob it also swallows ``libfoo.py``. A pattern
    that matches a ``.py``/``.yaml``/``.md`` path is a defect regardless of
    whether the file exists today.
    """
    offending_patterns = []
    probes = ("libprobe.py", "libprobe.yaml", "chisel_probe.yaml", "probe.db", "probe.exe", "probe.elf")
    for probe in probes:
        result = _git("check-ignore", "-v", "--no-index", probe)
        if result.returncode != 0:
            continue
        pattern = result.stdout.split("\t", 1)[0].rsplit(":", 1)[-1]
        if probe.endswith((".py", ".yaml", ".md")) and any(
            pattern == suspicious or pattern == f"/{suspicious}" for suspicious in SUSPICIOUS_PATTERNS
        ):
            offending_patterns.append((probe, pattern))
    assert offending_patterns == [], f"over-broad .gitignore patterns: {offending_patterns}"
