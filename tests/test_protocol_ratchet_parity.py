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


@pytest.mark.parametrize(
    "root",
    [
        ROOT / "external/.exploit/beacon",
        ROOT / "external/.exploit/blacksandbeacon",
    ],
)
def test_c_lb2_session_ids_and_strict_base64(root):
    from modules.beacon_protocol import respond_handshake

    lib = _build_lb2(root)
    if lib is None:
        pytest.skip("gcc or external beacon tree unavailable")
    lib.lb2_session_id_valid.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.lb2_session_id_valid.restype = ctypes.c_int
    assert lib.lb2_session_id_valid(b"abc-DEF_123", 11) == 1
    assert lib.lb2_session_id_valid(b"bad\r\nX-Evil: 1", 16) == 0
    assert lib.lb2_session_id_valid(b"", 0) == 0
    assert lib.lb2_session_id_valid(b"x" * 256, 256) == 0
    lib.lb2_client_init.argtypes = [ctypes.c_void_p]
    lib.lb2_client_init.restype = ctypes.c_int
    lib.lb2_client_hello.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t)]
    lib.lb2_client_hello.restype = ctypes.c_int
    lib.lb2_client_finish.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p]
    lib.lb2_client_finish.restype = ctypes.c_int

    client = ctypes.create_string_buffer(8192)
    assert lib.lb2_client_init(client) == 0
    hello_ptr = ctypes.c_char_p()
    hello_len = ctypes.c_size_t()
    assert lib.lb2_client_hello(client, ctypes.byref(hello_ptr), ctypes.byref(hello_len)) == 0
    hello = ctypes.string_at(hello_ptr, hello_len.value)
    reply, _keys = respond_handshake(hello)
    keys = _CKeys()
    assert lib.lb2_client_finish(client, reply, len(reply), ctypes.byref(keys)) == 0

    bad_client = ctypes.create_string_buffer(8192)
    assert lib.lb2_client_init(bad_client) == 0
    bad_ptr = ctypes.c_char_p()
    bad_len = ctypes.c_size_t()
    assert lib.lb2_client_hello(bad_client, ctypes.byref(bad_ptr), ctypes.byref(bad_len)) == 0
    bad_hello = ctypes.string_at(bad_ptr, bad_len.value)
    bad_reply, _ = respond_handshake(bad_hello)
    marker = b'"x25519":"'
    index = bad_reply.index(marker) + len(marker)
    mutated = bad_reply[:index] + b"=" + bad_reply[index:]
    bad_keys = _CKeys()
    assert lib.lb2_client_finish(bad_client, mutated, len(mutated), ctypes.byref(bad_keys)) != 0


def test_c_beacon_hardening_sources():
    beacon = ROOT / "external/.exploit/beacon"
    if not (beacon / "beacon.c").is_file():
        pytest.skip("external beacon tree unavailable")
    generator = (beacon / "gen_beacon.sh").read_text(encoding="utf-8")
    template = (beacon / "templates" / "beacon.c.in").read_text(encoding="utf-8")
    generated = (beacon / "beacon.c").read_text(encoding="utf-8")
    assert "render_template.py templates/beacon.c.in beacon.c" in generator
    assert "render_template.py templates/stub.c.in stub.c" in generator
    for text in (template, generated):
        assert "lb2_session_id_valid(val, vlen)" in text
        assert "Response exceeds MAX_RESPONSE_SIZE" in text
        assert "total + got > LB2_MAX_FRAME" in text
        assert "operator_o9q7h8pw" not in text
        assert "q)Y#_Ge&fxRJoPnCo%^e" not in text
    assert 'C2_USER=""' in generator and 'C2_PASS=""' in generator
    assert "C2_PASS: [redacted]" in generator
    sample = (beacon / "implant_config_lazyown_auto.json").read_text(encoding="utf-8")
    assert "CHANGE_ME_C2_USER" in sample and "CHANGE_ME_C2_PASS" in sample
    black = ROOT / "external/.exploit/blacksandbeacon"
    if not (black / "beacons/v4/beacon.c").is_file():
        pytest.skip("external blacksandbeacon tree unavailable")
    common = (black / "include/beacon_common.c").read_text(encoding="utf-8")
    assert "BSB_HTTP_RESPONSE_MAX - mem->size" in common
    assert "lb2_session_id_valid(session_id, strlen(session_id))" in common
    assert "pin_rc != CURLE_OK" in common
    assert "lb2_session_id_valid(val, vlen)" in (black / "beacons/v4/beacon.c").read_text(encoding="utf-8")
