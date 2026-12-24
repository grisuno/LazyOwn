"""Cross-implementation parity for the LazyBeacon/2 ratchet contract."""

from __future__ import annotations

import ctypes
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from modules.beacon_protocol import SessionKeys, ratchet_for_session

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_BLOB = (
    "00000000000000000000000060258634a3f5ce32baf72382867fa8de151ea6d0c32920c84aa004d83eef"
)
FIXED_KEYS = SessionKeys(bytes(range(0, 32)), bytes(range(32, 64)), bytes(range(64, 96)))


class _CKeys(ctypes.Structure):
    _fields_ = [
        ("beacon_to_c2", ctypes.c_uint8 * 32),
        ("c2_to_beacon", ctypes.c_uint8 * 32),
        ("transcript_hash", ctypes.c_uint8 * 32),
    ]


def _build_lb2(root: Path) -> ctypes.CDLL | None:
    if shutil.which("gcc") is None or not ((root / "lb2/lb2.c").is_file() or (root / "include/lb2/lb2.c").is_file()):
        return None
    prefix = root / "include" if (root / "include/lb2/lb2.c").is_file() else root
    lb2 = prefix / "lb2"
    aes_src = prefix / "aes.c" if (prefix / "aes.c").is_file() else root / "aes.c"
    sources = [
        lb2 / "lb2.c",
        lb2 / "curve25519-donna.c",
        lb2 / "randombytes_impl.c",
        lb2 / "common/fips202.c",
        lb2 / "common/sha2.c",
        *sorted((lb2 / "mlkem").glob("*.c")),
        aes_src,
    ]
    target = Path(tempfile.mkdtemp(prefix="lb2-parity-")) / "liblb2.so"
    subprocess.run(
        [
            "gcc", "-shared", "-fPIC", "-O1",
            "-I", str(lb2), "-I", str(lb2 / "mlkem"), "-I", str(lb2 / "common"),
            "-I", str(prefix), *map(str, sources), "-o", str(target),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return ctypes.CDLL(str(target))


def _c_ratchet(lib: ctypes.CDLL, role: int) -> ctypes.Array:
    keys = _CKeys()
    keys.beacon_to_c2[:] = FIXED_KEYS.beacon_to_c2
    keys.c2_to_beacon[:] = FIXED_KEYS.c2_to_beacon
    keys.transcript_hash[:] = FIXED_KEYS.transcript_hash
    state = ctypes.create_string_buffer(8192)
    assert lib.lb2_ratchet_for_session(state, ctypes.byref(keys), role) == 0
    return state


def test_python_ratchet_fixed_vector_and_roles():
    initiator = ratchet_for_session(FIXED_KEYS, "initiator")
    responder = ratchet_for_session(FIXED_KEYS, "responder")
    epoch, counter, blob = initiator.seal(b"beacon tasking")
    assert (epoch, counter) == (0, 0)
    assert blob.hex() == EXPECTED_BLOB
    assert responder.open(epoch, counter, blob) == b"beacon tasking"
    with pytest.raises(ValueError):
        responder.open(epoch, counter, blob)


@pytest.mark.parametrize(
    "root",
    [
        ROOT / "external/.exploit/beacon",
        ROOT / "external/.exploit/blacksandbeacon",
    ],
)
def test_c_lb2_ratchet_matches_python_wire(root):
    lib = _build_lb2(root)
    if lib is None:
        pytest.skip("gcc or external beacon tree unavailable")
    out = ctypes.create_string_buffer(256)
    out_len = ctypes.c_size_t()
    epoch = ctypes.c_uint64()
    counter = ctypes.c_uint64()
    initiator = _c_ratchet(lib, 0)
    responder = _c_ratchet(lib, 1)
    assert lib.lb2_ratchet_seal(
        initiator, b"beacon tasking", 14, None, 0,
        out, 256, ctypes.byref(out_len), ctypes.byref(epoch), ctypes.byref(counter),
    ) == 0
    assert (epoch.value, counter.value) == (0, 0)
    assert bytes(out.raw[:out_len.value]).hex() == EXPECTED_BLOB
    plain = ctypes.create_string_buffer(256)
    plain_len = ctypes.c_size_t()
    assert lib.lb2_ratchet_open(
        responder, epoch, counter, out, out_len.value, None, 0,
        plain, 256, ctypes.byref(plain_len),
    ) == 0
    assert bytes(plain.raw[:plain_len.value]) == b"beacon tasking"
    assert lib.lb2_ratchet_open(
        responder, epoch, counter, out, out_len.value, None, 0,
        plain, 256, ctypes.byref(plain_len),
    ) != 0


def test_go_ratchet_test_runs_when_go_present():
    if shutil.which("go") is None:
        pytest.skip("go toolchain unavailable")
    source = ROOT / "sessions/implant/beacon_protocol.go"
    test_file = ROOT / "sessions/implant/beacon_protocol_test.go"
    if not test_file.is_file():
        pytest.skip("Go beacon protocol test absent")
    work = Path(tempfile.mkdtemp(prefix="go-ratchet-"))
    shutil.copy2(source, work / "beacon_protocol.go")
    shutil.copy2(test_file, work / "beacon_protocol_test.go")
    (work / "go.mod").write_text("module implant\ngo 1.26.0\n", encoding="utf-8")
    result = subprocess.run(
        ["go", "test", "./..."], cwd=work, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr
    shutil.rmtree(work, ignore_errors=True)
