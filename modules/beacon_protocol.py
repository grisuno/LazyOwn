"""Unified LazyBeacon/2 protocol contract with hybrid post-quantum key exchange.

Every implant family (Go, Windows C beacon, BlackSandBeacon, CompressLoader
and diskless/fleeless variants) speaks the same envelope and session
establishment contract:

* hybrid KEM: ephemeral X25519 plus ML-KEM-768 (FIPS 203);
* HKDF-SHA256 key separation into one key per direction;
* AES-256-GCM frames with explicit direction, monotonic counter and AAD;
* replay window validation on the receiver.

The C2 server can still decode the legacy AES-CFB wire format for existing
deployments, but new builds advertise ``lazybeacon/2`` and the registry can
require it (``beaconing.allow_legacy_fallback = false``).

Contracts:
    - :func:`start_handshake` / :func:`respond_handshake`: one hybrid KEM
      exchange producing :class:`SessionKeys` for both peers.
    - :func:`seal_frame` / :func:`open_frame`: AEAD framing with direction,
      counter and associated data.
    - :class:`ReplayWindow`: bounded monotonic replay protection per direction.
"""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

try:
    from cryptography.hazmat.primitives.asymmetric import mlkem as _native_mlkem
except ImportError:  # cryptography < 49: use the vendored FIPS 203 fallback
    _native_mlkem = None

PROTOCOL_ID = "lazybeacon/2"
PROTOCOL_VERSION = 2
FRAME_MAGIC = b"LZB2"
KEM_SUITE = "X25519+ML-KEM-768"
MLKEM_PARAMETER_SET = "ML-KEM-768"
DIRECTION_BEACON_TO_C2 = 0
DIRECTION_C2_TO_BEACON = 1
_KEY_INFO = b"lazybeacon/2 session keys"
_HELLO_DOMAIN = b"lazybeacon/2 hello"
_REPLY_DOMAIN = b"lazybeacon/2 reply"
MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_COUNTER = (1 << 63) - 1
HEADER_BYTES = len(FRAME_MAGIC) + 1 + 1 + 8


class ProtocolError(ValueError):
    """Raised when a handshake, frame or protocol parameter is invalid."""


class _FallbackMLKEMPublic:
    """Adapter exposing the cryptography ML-KEM public key surface."""

    def __init__(self, raw: bytes) -> None:
        self._raw = bytes(raw)

    def public_bytes_raw(self) -> bytes:
        """Return the 1184-byte ML-KEM-768 encapsulation key."""
        return self._raw

    def encapsulate(self) -> tuple[bytes, bytes]:
        """Return ``(shared_secret, ciphertext)``."""
        from modules._kyber.kyber_py.ml_kem import ML_KEM_768

        shared, ciphertext = ML_KEM_768.encaps(self._raw)
        return shared, ciphertext


class _FallbackMLKEMPrivate:
    """Adapter exposing the cryptography ML-KEM private key surface."""

    def __init__(self, raw: bytes) -> None:
        self._raw = bytes(raw)
        self._public: _FallbackMLKEMPublic | None = None

    @classmethod
    def generate(cls) -> _FallbackMLKEMPrivate:
        """Generate a fresh ML-KEM-768 key pair."""
        from modules._kyber.kyber_py.ml_kem import ML_KEM_768

        _ek, dk = ML_KEM_768.keygen()
        return cls(dk)

    def public_key(self) -> _FallbackMLKEMPublic:
        """Return the matching encapsulation key."""
        if self._public is None:
            # kyber-py stores the encapsulation key inside the secret key bytes.
            ek = self._raw[384 * 3 : 768 * 3 + 32]
            self._public = _FallbackMLKEMPublic(ek)
        return self._public

    def decapsulate(self, ciphertext: bytes) -> bytes:
        """Recover the shared secret from one ciphertext."""
        from modules._kyber.kyber_py.ml_kem import ML_KEM_768

        return ML_KEM_768.decaps(self._raw, bytes(ciphertext))


def _mlkem_generate_private():
    """Generate one ML-KEM-768 private key using native or vendored code."""
    if _native_mlkem is not None:
        return _native_mlkem.MLKEM768PrivateKey.generate()
    return _FallbackMLKEMPrivate.generate()


def _mlkem_public_from_bytes(raw: bytes):
    """Parse one ML-KEM-768 encapsulation key from raw bytes."""
    if _native_mlkem is not None:
        try:
            return _native_mlkem.MLKEM768PublicKey.from_public_bytes(raw)
        except Exception as exc:
            raise ProtocolError(f"invalid ML-KEM-768 public key: {exc}") from exc
    if len(raw) != 1184:
        raise ProtocolError("invalid ML-KEM-768 public key length")
    return _FallbackMLKEMPublic(raw)


@dataclass(frozen=True)
class SessionKeys:
    """Directional AES-256-GCM keys derived from one hybrid KEM exchange.

    Attributes:
        beacon_to_c2: Key used by the beacon when sending (reports).
        c2_to_beacon: Key used by the server when sending (commands).
        transcript_hash: SHA-256 of the full handshake transcript.
        kem_suite: Human-readable KEM suite identifier.
    """

    beacon_to_c2: bytes
    c2_to_beacon: bytes
    transcript_hash: bytes
    kem_suite: str = KEM_SUITE

    def key_for(self, direction: int) -> bytes:
        """Return the key for one wire direction.

        Args:
            direction: ``0`` beacon-to-C2 or ``1`` C2-to-beacon.

        Returns:
            The 32-byte AES-256 key.

        Raises:
            ProtocolError: When the direction is unknown.
        """
        if direction == DIRECTION_BEACON_TO_C2:
            return self.beacon_to_c2
        if direction == DIRECTION_C2_TO_BEACON:
            return self.c2_to_beacon
        raise ProtocolError(f"unknown direction: {direction!r}")


def _b64e(data: bytes) -> str:
    """Encode bytes as compact base64 text."""
    return base64.b64encode(data).decode("ascii")


def _b64d(text: object, label: str) -> bytes:
    """Decode base64 text with a bounded length and clear errors."""
    raw = str(text or "").strip()
    if not raw or len(raw) > 8192:
        raise ProtocolError(f"invalid {label} encoding length")
    try:
        return base64.b64decode(raw, validate=True)
    except (ValueError, TypeError) as exc:
        raise ProtocolError(f"invalid {label} base64: {exc}") from exc


def _derive_keys(
    shared_x25519: bytes,
    shared_mlkem: bytes,
    hello: bytes,
    reply: bytes,
    transcript: bytes,
) -> SessionKeys:
    """Derive directional session keys from both KEM shared secrets."""
    if len(shared_x25519) != 32 or len(shared_mlkem) != 32:
        raise ProtocolError("hybrid KEM produced an invalid shared secret length")
    salt = hashes.Hash(hashes.SHA256())
    salt.update(_HELLO_DOMAIN + b"\x00" + hello + b"\x00" + _REPLY_DOMAIN + b"\x00" + reply)
    transcript_hash = salt.finalize()
    material = HKDF(
        algorithm=hashes.SHA256(),
        length=64,
        salt=transcript_hash,
        info=_KEY_INFO + b"\x00" + transcript,
    ).derive(shared_x25519 + shared_mlkem)
    return SessionKeys(
        beacon_to_c2=material[:32],
        c2_to_beacon=material[32:],
        transcript_hash=transcript_hash,
    )


def _nonce(counter: int) -> bytes:
    """Build the 12-byte AES-GCM nonce for one counter value."""
    if not 0 <= counter <= MAX_COUNTER:
        raise ProtocolError(f"counter out of range: {counter!r}")
    return b"\x00\x00\x00\x00" + counter.to_bytes(8, "big")


def _header(direction: int, counter: int) -> bytes:
    """Build the authenticated frame header."""
    if direction not in (DIRECTION_BEACON_TO_C2, DIRECTION_C2_TO_BEACON):
        raise ProtocolError(f"invalid direction: {direction!r}")
    if not 0 <= counter <= MAX_COUNTER:
        raise ProtocolError(f"counter out of range: {counter!r}")
    return FRAME_MAGIC + bytes((PROTOCOL_VERSION, direction)) + counter.to_bytes(8, "big")


class HandshakeInitiator:
    """Client side of the hybrid X25519 + ML-KEM-768 handshake.

    Create one initiator per beacon session; ``hello`` is sent to the C2
    handshake endpoint and ``finish`` consumes the server reply to derive
    the directional session keys.
    """

    def __init__(self) -> None:
        self._x25519_private = x25519.X25519PrivateKey.generate()
        self._mlkem_private = _mlkem_generate_private()
        self._hello: bytes | None = None
        self._keys: SessionKeys | None = None

    def hello(self) -> bytes:
        """Return the encoded client hello message (idempotent)."""
        if self._hello is None:
            self._hello = json.dumps(
                {
                    "protocol": PROTOCOL_ID,
                    "kem": KEM_SUITE,
                    "x25519": _b64e(self._x25519_private.public_key().public_bytes_raw()),
                    "mlkem768": _b64e(self._mlkem_private.public_key().public_bytes_raw()),
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        return self._hello

    def finish(self, reply: bytes | str) -> SessionKeys:
        """Consume the server reply and derive the session keys.

        Args:
            reply: Raw JSON reply or base64 text of it.

        Returns:
            The derived :class:`SessionKeys`.

        Raises:
            ProtocolError: When the reply is malformed, wrong protocol,
                or the KEM exchange fails.
        """
        if self._keys is not None:
            raise ProtocolError("handshake already finished")
        hello = self.hello()
        raw_reply = reply.encode("utf-8") if isinstance(reply, str) else bytes(reply)
        try:
            data = json.loads(raw_reply.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            try:
                raw_reply = base64.b64decode(raw_reply)
                data = json.loads(raw_reply.decode("utf-8"))
            except Exception as exc2:
                raise ProtocolError(f"malformed handshake reply: {exc}") from exc2
        if not isinstance(data, dict) or data.get("protocol") != PROTOCOL_ID:
            raise ProtocolError("handshake reply protocol mismatch")
        if data.get("kem") != KEM_SUITE:
            raise ProtocolError("handshake reply KEM mismatch")
        peer_raw = _b64d(data.get("x25519"), "server x25519")
        ct = _b64d(data.get("mlkem768"), "server mlkem ciphertext")
        if len(peer_raw) != 32:
            raise ProtocolError("invalid server X25519 key length")
        if len(ct) != 1088:
            raise ProtocolError("invalid ML-KEM-768 ciphertext length")
        try:
            peer = x25519.X25519PublicKey.from_public_bytes(peer_raw)
            shared_x = self._x25519_private.exchange(peer)
            shared_m = self._mlkem_private.decapsulate(ct)
        except Exception as exc:
            raise ProtocolError(f"hybrid KEM finish failed: {exc}") from exc
        self._keys = _derive_keys(shared_x, shared_m, hello, raw_reply, hello + raw_reply)
        return self._keys


class HandshakeResponder:
    """Server side of the hybrid X25519 + ML-KEM-768 handshake."""

    def respond(self, hello: bytes | str) -> tuple[bytes, SessionKeys]:
        """Consume a client hello and return ``(reply_bytes, session_keys)``.

        Args:
            hello: Raw JSON hello bytes/text from :class:`HandshakeInitiator`.

        Returns:
            Tuple of server reply bytes and derived :class:`SessionKeys`.

        Raises:
            ProtocolError: When the hello is malformed or KEM operations fail.
        """
        raw_hello = hello.encode("utf-8") if isinstance(hello, str) else bytes(hello)
        try:
            data = json.loads(raw_hello.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            try:
                data = json.loads(base64.b64decode(raw_hello).decode("utf-8"))
            except Exception as exc2:
                raise ProtocolError(f"malformed handshake hello: {exc}") from exc2
        if not isinstance(data, dict) or data.get("protocol") != PROTOCOL_ID:
            raise ProtocolError("handshake hello protocol mismatch")
        if data.get("kem") != KEM_SUITE:
            raise ProtocolError("handshake hello KEM mismatch")
        client_x_raw = _b64d(data.get("x25519"), "client x25519")
        client_m_raw = _b64d(data.get("mlkem768"), "client mlkem public key")
        if len(client_x_raw) != 32:
            raise ProtocolError("invalid client X25519 key length")
        if len(client_m_raw) != 1184:
            raise ProtocolError("invalid ML-KEM-768 public key length")
        server_x = x25519.X25519PrivateKey.generate()
        try:
            shared_x = server_x.exchange(x25519.X25519PublicKey.from_public_bytes(client_x_raw))
            client_mlkem = _mlkem_public_from_bytes(client_m_raw)
            shared_m, ciphertext = client_mlkem.encapsulate()
        except Exception as exc:
            raise ProtocolError(f"hybrid KEM respond failed: {exc}") from exc
        reply = json.dumps(
            {
                "protocol": PROTOCOL_ID,
                "kem": KEM_SUITE,
                "x25519": _b64e(server_x.public_key().public_bytes_raw()),
                "mlkem768": _b64e(ciphertext),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        keys = _derive_keys(shared_x, shared_m, raw_hello, reply, raw_hello + reply)
        return reply, keys


def ratchet_for_session(keys: SessionKeys, role: str = "initiator"):
    """Derive an epoch ratchet state from established Beacon/2 session keys.

    Args:
        keys: Directional session keys from the hybrid handshake.
        role: ``initiator`` (beacon) or ``responder`` (C2).

    Returns:
        A :class:`modules.key_ratchet.RatchetSession` driven by a domain-separated
        root key derived from both directional keys and the transcript hash.
    """
    from modules.key_ratchet import RatchetSession

    root = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=keys.transcript_hash,
        info=_KEY_INFO + b"\x00ratchet-root",
    ).derive(keys.beacon_to_c2 + keys.c2_to_beacon)
    return RatchetSession(root_key=root, role=role)


def start_handshake() -> HandshakeInitiator:
    """Return a fresh handshake initiator."""
    return HandshakeInitiator()


def respond_handshake(hello: bytes | str) -> tuple[bytes, SessionKeys]:
    """Run the server half of a handshake."""
    return HandshakeResponder().respond(hello)


@dataclass
class ReplayWindow:
    """Bounded monotonic replay window for one direction key.

    Counters must be strictly increasing or belong to the accepted
    out-of-order window and never seen before. The window is bounded so a
    long-lived beacon cannot grow memory without limit.

    Attributes:
        size: Number of recent counters tracked below the highest one.
        highest: Highest authenticated counter observed.
        seen: Bitmask of counters in ``(highest - size, highest]``.
    """

    size: int = 1024
    highest: int = -1
    seen: set[int] = field(default_factory=set)

    def accepts(self, counter: int) -> bool:
        """Return whether a counter would be accepted (without recording it)."""
        if not 0 <= counter <= MAX_COUNTER:
            return False
        if counter > self.highest:
            return True
        if self.highest - counter > self.size:
            return False
        return counter not in self.seen

    def remember(self, counter: int) -> None:
        """Record an authenticated counter."""
        if counter > self.highest:
            cutoff = counter - self.size
            if cutoff > 0:
                self.seen = {item for item in self.seen if item > cutoff}
            self.highest = counter
            self.seen.add(counter)
            return
        if self.highest - counter <= self.size:
            self.seen.add(counter)

    def clone(self) -> ReplayWindow:
        """Return an independent copy."""
        return ReplayWindow(size=self.size, highest=self.highest, seen=set(self.seen))


def seal_frame(
    keys: SessionKeys,
    direction: int,
    counter: int,
    plaintext: bytes,
    aad: bytes = b"",
) -> bytes:
    """Encrypt one protocol frame.

    Args:
        keys: Session keys.
        direction: ``0`` beacon-to-C2 or ``1`` C2-to-beacon.
        counter: Unique monotonic counter for the key/direction.
        plaintext: Application payload.
        aad: Additional authenticated data bound to the frame.

    Returns:
        Header || ciphertext+tag bytes.

    Raises:
        ProtocolError: When parameters are invalid or the payload is too big.
    """
    body = bytes(plaintext)
    if len(body) > MAX_FRAME_BYTES:
        raise ProtocolError("frame plaintext too large")
    header = _header(direction, int(counter))
    nonce = _nonce(int(counter))
    ciphertext = AESGCM(keys.key_for(direction)).encrypt(nonce, body, header + bytes(aad))
    return header + ciphertext


def open_frame(
    keys: SessionKeys,
    direction: int,
    frame: bytes,
    aad: bytes = b"",
    replay: ReplayWindow | None = None,
) -> bytes:
    """Authenticate and decrypt one protocol frame.

    Args:
        keys: Session keys.
        direction: Expected direction (key and header must agree).
        frame: Raw frame bytes from :func:`seal_frame`.
        aad: Additional authenticated data used during sealing.
        replay: Optional replay window updated only after authentication.

    Returns:
        The decrypted plaintext bytes.

    Raises:
        ProtocolError: On malformed frames, direction mismatch, AEAD failure,
            or replay rejection.
    """
    raw = bytes(frame)
    if len(raw) < HEADER_BYTES + 16 or len(raw) > HEADER_BYTES + MAX_FRAME_BYTES + 16:
        raise ProtocolError("frame length invalid")
    if raw[:4] != FRAME_MAGIC:
        raise ProtocolError("frame magic mismatch")
    version = raw[4]
    if version != PROTOCOL_VERSION:
        raise ProtocolError(f"unsupported protocol version: {version}")
    frame_direction = raw[5]
    if frame_direction != direction:
        raise ProtocolError("frame direction mismatch")
    counter = int.from_bytes(raw[6:14], "big")
    if replay is not None and not replay.accepts(counter):
        raise ProtocolError("replayed or expired frame counter")
    header = raw[:HEADER_BYTES]
    try:
        plaintext = AESGCM(keys.key_for(direction)).decrypt(
            _nonce(counter),
            raw[HEADER_BYTES:],
            header + bytes(aad),
        )
    except InvalidTag as exc:
        raise ProtocolError("frame authentication failed") from exc
    if replay is not None:
        replay.remember(counter)
    return plaintext


class HandshakeSessions:
    """Bounded, expiring in-memory handshake session store for the C2.

    The server keeps the derived directional keys and hands the beacon only
    an opaque session id plus the public reply. Session keys never leave the
    server process.

    Args:
        ttl_sec: Session lifetime in seconds.
        max_entries: Hard cap on live sessions (expired ones are swept first).
    """

    def __init__(self, ttl_sec: float = 300.0, max_entries: int = 4096) -> None:
        self.ttl_sec = max(30.0, float(ttl_sec))
        self.max_entries = max(1, int(max_entries))
        self._sessions: dict[str, tuple[float, SessionKeys]] = {}
        self._lock = threading.Lock()

    def _sweep(self, now: float) -> None:
        expired = [sid for sid, (expires, _keys) in self._sessions.items() if expires <= now]
        for sid in expired:
            self._sessions.pop(sid, None)

    def create(self, keys: SessionKeys) -> str:
        """Store keys and return a fresh opaque session id."""
        now = time.time()
        session_id = secrets.token_urlsafe(24)
        with self._lock:
            self._sweep(now)
            if len(self._sessions) >= self.max_entries:
                oldest = min(self._sessions.items(), key=lambda item: item[1][0])[0]
                self._sessions.pop(oldest, None)
            self._sessions[session_id] = (now + self.ttl_sec, keys)
        return session_id

    def get(self, session_id: str) -> SessionKeys | None:
        """Return live keys for one session id, or None when expired/unknown."""
        with self._lock:
            entry = self._sessions.get(str(session_id))
            if entry is None:
                return None
            expires, keys = entry
            if expires <= time.time():
                self._sessions.pop(str(session_id), None)
                return None
            return keys

    def drop(self, session_id: str) -> bool:
        """Remove one session."""
        with self._lock:
            return self._sessions.pop(str(session_id), None) is not None

    def count(self) -> int:
        """Return the number of stored sessions after expiry sweeping."""
        with self._lock:
            self._sweep(time.time())
            return len(self._sessions)


def new_counter() -> int:
    """Return a random non-zero initial counter for a new session."""
    return secrets.randbits(62) + 1


__all__ = [
    "DIRECTION_BEACON_TO_C2",
    "DIRECTION_C2_TO_BEACON",
    "FRAME_MAGIC",
    "HEADER_BYTES",
    "KEM_SUITE",
    "MAX_COUNTER",
    "MLKEM_PARAMETER_SET",
    "PROTOCOL_ID",
    "PROTOCOL_VERSION",
    "HandshakeInitiator",
    "HandshakeResponder",
    "HandshakeSessions",
    "ProtocolError",
    "ReplayWindow",
    "SessionKeys",
    "new_counter",
    "open_frame",
    "ratchet_for_session",
    "respond_handshake",
    "seal_frame",
    "start_handshake",
]
