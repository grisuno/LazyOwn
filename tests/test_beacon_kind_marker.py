"""Regression: BSB keys are HKDF-derived, so the C2 must know the family
before serving the first queued command."""

from __future__ import annotations

from pathlib import Path

from modules.beacon_kinds import kind_for, remember_kind
from modules.beacon_loop import _platform_for, _wire_command


def test_kind_marker_round_trip(tmp_path: Path) -> None:
    remember_kind("bsb_host", "bsb", tmp_path)
    assert kind_for("bsb_host", tmp_path) == "bsb"
    assert kind_for("missing", tmp_path) == ""


def test_bsb_marker_selects_linux_platform(tmp_path: Path) -> None:
    remember_kind("bsb_host", "bsb", tmp_path)
    assert _platform_for(tmp_path, [], "bsb_host") == "linux"


def test_windows_exfil_is_not_rewritten_to_cat() -> None:
    assert _wire_command("exfil:%USERPROFILE%\\Desktop", "windows") == "exfil:%USERPROFILE%\\Desktop"
    assert _wire_command("exfil:/etc/passwd", "linux") == "cat /etc/passwd"
