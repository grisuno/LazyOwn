"""Cross-implementation parity for the LazyBeacon/2 ratchet and server-auth contract."""

from __future__ import annotations

import base64
import ctypes
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from modules.beacon_protocol import (
    DIRECTION_BEACON_TO_C2,
    ServerIdentity,
    SessionKeys,
    ratchet_for_session,
    ratchet_header,
    respond_handshake,
)

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_BLOB = (
    "00000000000000000000000060258634a3f5ce32baf72382867fc05ca3f62e8070dc4750229074c7e744"
)
FIXED_KEYS = SessionKeys(bytes(range(0, 32)), bytes(range(32, 64)), bytes(range(64, 96)))
PIN = ServerIdentity.from_private_bytes(bytes(range(1, 33)))


class _CKeys(ctypes.Structure):
    _fields_ = [
        ("beacon_to_c2", ctypes.c_uint8 * 32),
        ("c2_to_beacon", ctypes.c_uint8 * 32),
        ("transcript_hash", ctypes.c_uint8 * 32),
    ]


class _CServerIdentity(ctypes.Structure):
    _fields_ = [
        ("sk", ctypes.c_uint8 * 32),
        ("pub", ctypes.c_uint8 * 32),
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


def _pin_buf(raw: bytes) -> ctypes.Array:
    return (ctypes.c_uint8 * 32).from_buffer_copy(raw)


def _c_client(lib: ctypes.CDLL) -> tuple[ctypes.Array, bytes]:
    lib.lb2_client_init.argtypes = [ctypes.c_void_p]
    lib.lb2_client_init.restype = ctypes.c_int
    lib.lb2_client_hello.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t)]
    lib.lb2_client_hello.restype = ctypes.c_int
    lib.lb2_client_finish.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
    ]
    lib.lb2_client_finish.restype = ctypes.c_int
    client = ctypes.create_string_buffer(8192)
    assert lib.lb2_client_init(client) == 0
    hello_ptr = ctypes.c_char_p()
    hello_len = ctypes.c_size_t()
    assert lib.lb2_client_hello(client, ctypes.byref(hello_ptr), ctypes.byref(hello_len)) == 0
    return client, ctypes.string_at(hello_ptr, hello_len.value)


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

    # A bad tag must not advance receiver state: the valid frame still opens.
    fresh = _c_ratchet(lib, 1)
    tampered = bytearray(out.raw[:out_len.value])
    tampered[-1] ^= 1
    tampered_buf = ctypes.create_string_buffer(bytes(tampered))
    assert lib.lb2_ratchet_open(
        fresh, epoch, counter, tampered_buf, len(tampered), None, 0,
        plain, 256, ctypes.byref(plain_len),
    ) != 0
    assert lib.lb2_ratchet_open(
        fresh, epoch, counter, out, out_len.value, None, 0,
        plain, 256, ctypes.byref(plain_len),
    ) == 0

    # Nonce/counter mismatch is rejected before state changes.
    fresh2 = _c_ratchet(lib, 1)
    bad_nonce = bytearray(out.raw[:out_len.value])
    bad_nonce[11] ^= 1
    bad_nonce_buf = ctypes.create_string_buffer(bytes(bad_nonce))
    assert lib.lb2_ratchet_open(
        fresh2, epoch, counter, bad_nonce_buf, len(bad_nonce), None, 0,
        plain, 256, ctypes.byref(plain_len),
    ) != 0
    assert lib.lb2_ratchet_open(
        fresh2, epoch, counter, out, out_len.value, None, 0,
        plain, 256, ctypes.byref(plain_len),
    ) == 0


@pytest.mark.parametrize(
    "root",
    [
        ROOT / "external/.exploit/beacon",
        ROOT / "external/.exploit/blacksandbeacon",
    ],
)
def test_c_lb2_ratchet_frame_matches_python(root):
    lib = _build_lb2(root)
    if lib is None:
        pytest.skip("gcc or external beacon tree unavailable")
    sender = ratchet_for_session(FIXED_KEYS, "initiator")
    epoch, counter = sender.send_coordinates()
    header = ratchet_header(DIRECTION_BEACON_TO_C2, epoch, counter)
    _, _, blob = sender.seal(b"beacon tasking", aad=header)
    expected_frame = header + blob
    c_sender = _c_ratchet(lib, 0)
    frame = ctypes.create_string_buffer(512)
    frame_len = ctypes.c_size_t()
    assert lib.lb2_ratchet_seal_frame(
        c_sender, DIRECTION_BEACON_TO_C2, b"beacon tasking", 14, None, 0,
        frame, 512, ctypes.byref(frame_len), None, None,
    ) == 0
    assert bytes(frame.raw[:frame_len.value]) == expected_frame
    c_receiver = _c_ratchet(lib, 1)
    plain = ctypes.create_string_buffer(256)
    plain_len = ctypes.c_size_t()
    assert lib.lb2_ratchet_open_frame(
        c_receiver, DIRECTION_BEACON_TO_C2,
        frame, frame_len.value, None, 0, plain, 256, ctypes.byref(plain_len),
    ) == 0
    assert bytes(plain.raw[:plain_len.value]) == b"beacon tasking"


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


def test_go_responder_python_client_handshake_when_go_present():
    if shutil.which("go") is None:
        pytest.skip("go toolchain unavailable")
    source = ROOT / "sessions/implant/beacon_protocol.go"
    if not source.is_file():
        pytest.skip("Go beacon protocol absent")
    work = Path(tempfile.mkdtemp(prefix="go-handshake-"))
    shutil.copy2(source, work / "beacon_protocol.go")
    (work / "main.go").write_text(
        """package main

import (
    "encoding/base64"
    "encoding/hex"
    "encoding/json"
    "fmt"
    "io"
    "os"
)

func main() {
    mode := os.Args[1]
    if mode != "responder" {
        os.Exit(2)
    }
    sk, err := hex.DecodeString(os.Args[2])
    if err != nil {
        panic(err)
    }
    identity, err := NewBeaconServerIdentityFromPrivate(sk)
    if err != nil {
        panic(err)
    }
    hello, err := io.ReadAll(os.Stdin)
    if err != nil {
        panic(err)
    }
    var responder BeaconHybridResponder
    reply, keys, err := responder.Respond(hello, identity)
    if err != nil {
        panic(err)
    }
    out, err := json.Marshal(map[string]string{
        "reply": base64.StdEncoding.EncodeToString(reply),
        "b2c": hex.EncodeToString(keys.BeaconToC2),
        "c2b": hex.EncodeToString(keys.C2ToBeacon),
        "transcript": hex.EncodeToString(keys.TranscriptHash),
    })
    if err != nil {
        panic(err)
    }
    fmt.Println(string(out))
}
""",
        encoding="utf-8",
    )
    (work / "go.mod").write_text("module implant\ngo 1.26.0\n", encoding="utf-8")
    from modules.beacon_protocol import start_handshake

    identity = ServerIdentity.generate()
    initiator = start_handshake(identity.public_bytes)
    hello = initiator.hello()
    result = subprocess.run(
        ["go", "run", ".", "responder", identity.private_bytes.hex()],
        cwd=work,
        input=hello,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    payload = json.loads(result.stdout.decode("utf-8"))
    reply = base64.b64decode(payload["reply"])
    client_keys = initiator.finish(reply)
    assert client_keys.beacon_to_c2.hex() == payload["b2c"]
    assert client_keys.c2_to_beacon.hex() == payload["c2b"]
    assert client_keys.transcript_hash.hex() == payload["transcript"]


@pytest.mark.parametrize(
    "root",
    [
        ROOT / "external/.exploit/beacon",
        ROOT / "external/.exploit/blacksandbeacon",
    ],
)
def test_c_lb2_handshake_auth_parity_and_negatives(root):
    lib = _build_lb2(root)
    if lib is None:
        pytest.skip("gcc or external beacon tree unavailable")
    lib.lb2_server_identity_from_private.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.lb2_server_identity_from_private.restype = ctypes.c_int
    c_identity = _CServerIdentity()
    sk = _pin_buf(PIN.private_bytes)
    assert lib.lb2_server_identity_from_private(ctypes.byref(c_identity), sk) == 0
    assert bytes(c_identity.pub) == PIN.public_bytes

    client, hello = _c_client(lib)
    reply, python_keys = respond_handshake(hello, PIN)
    keys = _CKeys()
    pin = _pin_buf(PIN.public_bytes)
    assert lib.lb2_client_finish(client, reply, len(reply), pin, ctypes.byref(keys)) == 0
    assert bytes(keys.beacon_to_c2) == python_keys.beacon_to_c2
    assert bytes(keys.c2_to_beacon) == python_keys.c2_to_beacon
    assert bytes(keys.transcript_hash) == python_keys.transcript_hash

    wrong_client, wrong_hello = _c_client(lib)
    wrong_reply, _ = respond_handshake(wrong_hello, PIN)
    wrong_pin = _pin_buf(ServerIdentity.generate().public_bytes)
    wrong_keys = _CKeys()
    assert lib.lb2_client_finish(
        wrong_client, wrong_reply, len(wrong_reply), wrong_pin, ctypes.byref(wrong_keys)
    ) != 0

    missing_client, missing_hello = _c_client(lib)
    missing_reply, _ = respond_handshake(missing_hello, PIN)
    data = json.loads(missing_reply)
    data.pop("auth")
    missing_payload = json.dumps(data).encode()
    assert lib.lb2_client_finish(
        missing_client, missing_payload, len(missing_payload), pin, ctypes.byref(_CKeys())
    ) != 0

    tampered_client, tampered_hello = _c_client(lib)
    tampered_reply, _ = respond_handshake(tampered_hello, PIN)
    data = json.loads(tampered_reply)
    auth = bytearray(base64.b64decode(data["auth"]))
    auth[0] ^= 1
    data["auth"] = base64.b64encode(bytes(auth)).decode()
    tampered_payload = json.dumps(data).encode()
    assert lib.lb2_client_finish(
        tampered_client, tampered_payload, len(tampered_payload), pin, ctypes.byref(_CKeys())
    ) != 0

    low_client, low_hello = _c_client(lib)
    low_reply, _ = respond_handshake(low_hello, PIN)
    data = json.loads(low_reply)
    data["x25519"] = base64.b64encode(b"\x00" * 32).decode()
    low_payload = json.dumps(data).encode()
    assert lib.lb2_client_finish(
        low_client, low_payload, len(low_payload), pin, ctypes.byref(_CKeys())
    ) != 0


@pytest.mark.parametrize(
    "root",
    [
        ROOT / "external/.exploit/beacon",
        ROOT / "external/.exploit/blacksandbeacon",
    ],
)
def test_c_lb2_session_ids_and_strict_base64(root):
    lib = _build_lb2(root)
    if lib is None:
        pytest.skip("gcc or external beacon tree unavailable")
    lib.lb2_session_id_valid.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.lb2_session_id_valid.restype = ctypes.c_int
    assert lib.lb2_session_id_valid(b"abc-DEF_123", 11) == 1
    assert lib.lb2_session_id_valid(b"bad\r\nX-Evil: 1", 16) == 0
    assert lib.lb2_session_id_valid(b"", 0) == 0
    assert lib.lb2_session_id_valid(b"x" * 256, 256) == 0

    client, hello = _c_client(lib)
    reply, _keys = respond_handshake(hello, PIN)
    keys = _CKeys()
    pin = _pin_buf(PIN.public_bytes)
    assert lib.lb2_client_finish(client, reply, len(reply), pin, ctypes.byref(keys)) == 0

    bad_client, bad_hello = _c_client(lib)
    bad_reply, _ = respond_handshake(bad_hello, PIN)
    marker = b'"x25519":"'
    index = bad_reply.index(marker) + len(marker)
    mutated = bad_reply[:index] + b"=" + bad_reply[index:]
    bad_keys = _CKeys()
    assert lib.lb2_client_finish(
        bad_client, mutated, len(mutated), pin, ctypes.byref(bad_keys)
    ) != 0

    lib.lb2_json_field.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.lb2_json_field.restype = ctypes.c_int
    value = ctypes.c_char_p()
    value_len = ctypes.c_size_t()
    assert lib.lb2_json_field(b'{"a":"1"}', 9, b"a", ctypes.byref(value), ctypes.byref(value_len)) == 0
    assert lib.lb2_json_field(b'{"a":"1","a":"2"}', 17, b"a", ctypes.byref(value), ctypes.byref(value_len)) != 0
    assert lib.lb2_json_field(b'not-json', 8, b"a", ctypes.byref(value), ctypes.byref(value_len)) != 0


def test_c_randombytes_fallback_and_fail_closed(tmp_path):
    if shutil.which("gcc") is None:
        pytest.skip("gcc unavailable")
    beacon_root = ROOT / "external/.exploit/beacon"
    source = beacon_root / "lb2/randombytes_impl.c"
    include = beacon_root / "lb2/common"
    if not source.is_file():
        pytest.skip("external beacon tree unavailable")
    stub = tmp_path / "stub.c"
    stub.write_text(
        "#include <errno.h>\n#include <stddef.h>\n#include <sys/types.h>\n"
        "ssize_t fake_getrandom(void *buf, size_t buflen, unsigned int flags) {\n"
        "  (void)buf; (void)buflen; (void)flags; errno = ENOSYS; return -1;\n}\n"
        "int fake_open(const char *path, int flags, ...) {\n"
        "  (void)path; (void)flags; errno = EACCES; return -1;\n}\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.c"
    main.write_text(
        "#include <stdint.h>\n#include <stddef.h>\n"
        "int PQCLEAN_randombytes(uint8_t *output, size_t n);\n"
        "int main(int argc, char **argv) {\n"
        "  uint8_t buf[32] = {0};\n"
        "  int rc = PQCLEAN_randombytes(buf, sizeof(buf));\n"
        "  if (argc > 1) return rc == 0 ? 1 : 0;\n"
        "  if (rc != 0) return 1;\n"
        "  for (size_t i = 0; i < sizeof(buf); ++i) if (buf[i]) return 0;\n"
        "  return 1;\n}\n",
        encoding="utf-8",
    )
    fallback = tmp_path / "fallback"
    subprocess.run(
        [
            "gcc", "-I", str(include), str(main), str(stub), str(source),
            "-Dgetrandom=fake_getrandom", "-o", str(fallback),
        ],
        check=True, capture_output=True, text=True,
    )
    assert subprocess.run([str(fallback)], check=False).returncode == 0
    failure = tmp_path / "failure"
    subprocess.run(
        [
            "gcc", "-I", str(include), str(main), str(stub), str(source),
            "-Dgetrandom=fake_getrandom", "-Dopen=fake_open", "-o", str(failure),
        ],
        check=True, capture_output=True, text=True,
    )
    assert subprocess.run([str(failure), "fail"], check=False).returncode == 0


def test_c_beacon_hardening_sources():
    beacon = ROOT / "external/.exploit/beacon"
    if not (beacon / "beacon.c").is_file():
        pytest.skip("external beacon tree unavailable")
    generator = (beacon / "gen_beacon.sh").read_text(encoding="utf-8")
    template = (beacon / "templates" / "beacon.c.in").read_text(encoding="utf-8")
    generated = (beacon / "beacon.c").read_text(encoding="utf-8")
    assert "render_template.py templates/beacon.c.in beacon.c" in generator
    assert "render_template.py templates/stub.c.in stub.c" in generator
    assert "--server-pubkey" in generator
    for text in (template, generated):
        assert "lb2_session_id_valid(val, vlen)" in text
        assert "Response exceeds MAX_RESPONSE_SIZE" in text
        assert "total + got > (size_t)LB2_MAX_FRAME + LB2_RATCHET_FRAME_HEADER_BYTES" in text
        assert "lb2_client_finish(&g_lb2_client, reply, reply_len, pinned" in text
        assert "lb2_ratchet_open_frame" in text and "lb2_ratchet_seal_frame" in text
        assert "LB2_SERVER_PUBKEY_HEX" in text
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
