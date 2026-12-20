"""BlackSandBeacon v4 / BlackWraith integration contract tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BSB = ROOT / "external" / ".exploit" / "blacksandbeacon"


def _require_checkout() -> None:
    if not BSB.is_dir():
        pytest.skip("blacksandbeacon checkout absent")


def test_v4_blackwraith_sources_are_shipped():
    _require_checkout()
    for relative in (
        "beacons/v4/beacon.c",
        "include/bw_pipeline.c",
        "include/bw_slot.c",
        "include/bw_stealth.c",
        "include/bw_loader.c",
        "include/bw_io.c",
        "include/bw_jump.S",
    ):
        assert (BSB / relative).is_file(), relative
    beacon = (BSB / "beacons" / "v4" / "beacon.c").read_text(encoding="utf-8")
    assert "bw_pipeline_compile" in beacon
    assert "bw_slot_load" in beacon
    assert "bw_masquerade" in beacon
    assert "bw_self_delete" in beacon
    assert "execute " in beacon
    assert "bof:" in beacon


def test_makefile_selects_v4_when_toolchain_available():
    _require_checkout()
    makefile = (BSB / "Makefile").read_text(encoding="utf-8")
    assert "beacon-bw:" in makefile
    assert "BEACON_V4" in makefile
    assert "HAS_BW_TOOLS" in makefile
    assert "beacon-bw" in makefile
    assert "BOF" in makefile


def test_v4_config_stealth_contract_is_parsed_in_c_and_python():
    _require_checkout()
    header = (BSB / "include" / "config.h").read_text(encoding="utf-8")
    parser = (BSB / "include" / "config.c").read_text(encoding="utf-8")
    python = (BSB / "include" / "config_py.py").read_text(encoding="utf-8")
    for field in ("masq", "self_delete", "anti_debug", "wipe_env", "seal_state", "compile_in_memory"):
        assert field in header
        assert field in parser
        assert field in python


@pytest.mark.skipif(
    not (BSB / "Makefile").is_file()
    or shutil.which("gcc") is None
    or not (Path.home() / "src_note" / "c" / "boot" / "repo" / "miniGCC" / "minigcc.c").is_file(),
    reason="gcc or BlackWraith miniGCC/ld/cvm toolchain unavailable",
)
def test_v4_compile_on_victim_binary_builds(tmp_path):
    source = tmp_path / "bsb"
    shutil.copytree(BSB, source, ignore=shutil.ignore_patterns("build", ".git", "__pycache__"))
    import subprocess

    tools = Path.home() / "src_note" / "c" / "boot" / "repo"
    result = subprocess.run(
        ["make", "-C", str(source), f"TOOLS={tools}", "beacon-bw"],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr[-1000:] or result.stdout[-1000:]
    binary = source / "build" / "beacon-bw"
    assert binary.is_file() and binary.read_bytes().startswith(b"\x7fELF")
