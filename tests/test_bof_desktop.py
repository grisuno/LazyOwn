"""Desktop capture plumbing: BOF output parsing, BMP rendering, catalog
and chain registration for the desktop_vnc pair (Windows + Linux beacons).

Covers the operator flow ``bof_desktop`` builds on: the ``LZDESKTOP1``
block the two BOFs stream through the beacon output, the RLE gray frame,
the viewable BMP artefact under ``sessions/screenshots/`` and the
delivery contracts (bofs YAML + gym chains)."""

from __future__ import annotations

import base64
import struct
from pathlib import Path

import pytest

from modules.bof_delivery import (
    desktop_bof_for_client,
    expand_rle_gray,
    extract_desktop_capture,
    gray_to_bmp,
    save_desktop_capture,
)
from modules.bof_registry import BofMarketplace, find_client_artifact


def _rle(pixels: bytes) -> bytes:
    out = b""
    index = 0
    while index < len(pixels):
        value = pixels[index]
        run = 1
        while index + run < len(pixels) and pixels[index + run] == value and run < 255:
            run += 1
        out += bytes([run, value])
        index += run
    return out


def _capture_output(pixels: bytes, width: int, height: int) -> str:
    encoded = base64.b64encode(_rle(pixels)).decode()
    return (
        "[BOF] 20824 bytes, args 'snap 50'\n"
        f"LZDESKTOP1 size={width}x{height} scale=50 fmt=gray-rle b64={len(encoded)}\n"
        f"{encoded}\n"
        f"[dvnc] snap {width * 2}x{height * 2} -> {width}x{height}\n"
    )


def test_extract_desktop_capture_parses_block():
    output = _capture_output(bytes([0x20]) * 48, 8, 6)
    capture = extract_desktop_capture(output)
    assert capture is not None
    assert capture["width"] == 8
    assert capture["height"] == 6
    assert capture["scale"] == 50
    assert expand_rle_gray(capture["raw"], 8, 6) == bytes([0x20]) * 48


def test_extract_desktop_capture_returns_none_without_block():
    assert extract_desktop_capture("[WHOAMI] user: root") is None
    assert extract_desktop_capture("") is None


def test_extract_desktop_capture_rejects_truncated_payload():
    header = "LZDESKTOP1 size=8x6 scale=50 fmt=gray-rle b64=999\nAAAA\n"
    assert extract_desktop_capture(header) is None


def test_expand_rle_gray_multicolor_and_runs():
    pixels = bytes([0x10] * 10 + [0xF0] * 5 + [0x00] * 1)
    capture = extract_desktop_capture(_capture_output(pixels, 8, 2))
    assert expand_rle_gray(capture["raw"], 8, 2) == pixels


def test_expand_rle_gray_short_payload_raises():
    with pytest.raises(ValueError):
        expand_rle_gray(b"\x02\x10", 8, 6)


def test_gray_to_bmp_layout():
    width, height = 4, 2
    gray = bytes([0x40] * 8)
    bmp = gray_to_bmp(gray, width, height)
    assert bmp[:2] == b"BM"
    file_size = struct.unpack_from("<I", bmp, 2)[0]
    assert file_size == len(bmp)
    pixel_offset = struct.unpack_from("<I", bmp, 10)[0]
    assert pixel_offset == 54 + 1024
    assert struct.unpack_from("<i", bmp, 18)[0] == width
    assert struct.unpack_from("<i", bmp, 22)[0] == height
    assert struct.unpack_from("<H", bmp, 28)[0] == 8
    rows = bmp[pixel_offset:]
    row_size = (width + 3) & ~3
    assert rows[:row_size] == bytes([0x40]) * width + b"\x00" * (row_size - width)
    assert rows[row_size : row_size + width] == bytes([0x40]) * width


def test_save_desktop_capture_writes_bmp(tmp_path):
    from modules.bof_delivery import BofDeliveryConfig

    output = _capture_output(bytes([0x30]) * 48, 8, 6)
    config = BofDeliveryConfig(sessions_dir=tmp_path)
    path = save_desktop_capture("lab_beacon", output, config=config)
    assert path is not None
    saved = Path(path)
    assert saved.parent == tmp_path / "screenshots"
    assert saved.name.startswith("lab_beacon_")
    assert saved.read_bytes()[:2] == b"BM"


def test_save_desktop_capture_returns_none_without_capture(tmp_path):
    from modules.bof_delivery import BofDeliveryConfig

    config = BofDeliveryConfig(sessions_dir=tmp_path)
    assert save_desktop_capture("lab_beacon", "no capture here", config=config) is None


def test_desktop_bof_for_client_platforms():
    assert desktop_bof_for_client("windows") == "desktop_vnc"
    assert desktop_bof_for_client("linux_beacon") == "desktop_vnc_linux"
    assert desktop_bof_for_client("") == "desktop_vnc_linux"


def test_desktop_bof_catalog_entries_resolve_their_own_artifact():
    marketplace = BofMarketplace(sessions_dir="sessions")
    windows = marketplace.catalog.get("desktop_vnc")
    linux = marketplace.catalog.get("desktop_vnc_linux")
    assert windows.client == "beacon" and windows.platform.value == "windows"
    assert linux.client == "blacksandbeacon" and linux.platform.value == "linux"
    windows_artifact = find_client_artifact(windows)
    linux_artifact = find_client_artifact(linux)
    assert windows_artifact is not None and Path(windows_artifact).name.startswith("desktop_vnc")
    assert "blacksandbeacon" not in windows_artifact
    assert Path(windows_artifact).is_file()
    if linux_artifact is None or "blacksandbeacon" not in Path(linux_artifact).as_posix():
        pytest.skip("BlacksandBeacon desktop_vnc BOF is not built in this checkout")
    assert Path(linux_artifact).as_posix().endswith(linux.client_artifact)
    assert Path(linux_artifact).is_file()


def test_desktop_bof_sources_carry_all_modes():
    windows_source = Path("external/.exploit/beacon/bof/desktop_vnc/desktop_vnc.c")
    linux_source = Path("external/.exploit/blacksandbeacon/bof/desktop_vnc/bof.c")
    if not windows_source.is_file() or not linux_source.is_file():
        pytest.skip("beacon source checkouts absent")
    for source in (windows_source, linux_source):
        text = source.read_text()
        assert "go_snap" in text
        assert "go_serve" in text
        assert "go_stop" in text
        assert "RFB 003.008" in text
        assert "LZDESKTOP1" in text


def test_windows_beacon_bof_wire_contract():
    source = Path("external/.exploit/beacon/beacon.c").read_text()
    assert "bof_base64_decode" in source
    assert "bof_capture_reset" in source
    assert "bof_capture_end" in source


def test_desktop_chains_registered():
    from modules.chain_registry import get

    msf = get("gym_metasploitable_ms2_desktop_vnc")
    winbox = get("gym_winbox_desktop_vnc")
    assert msf is not None and msf.extends == "gym_metasploitable_ms2_beacon_bofs"
    assert winbox is not None and winbox.extends == "apt_compressloader_beacon"
    run_ids = [step.id for step in msf.steps]
    assert "desktop_snap" in run_ids and "desktop_serve" in run_ids and "desktop_stop" in run_ids
    assert "scope_add" in run_ids
    win_ids = [step.id for step in winbox.steps]
    assert "desktop_snap" in win_ids and "desktop_serve" in win_ids and "desktop_stop" in win_ids
    assert "scope_add" in win_ids
