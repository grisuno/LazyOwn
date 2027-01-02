"""Forward-secure symmetric rekey/ratchet for long-dwell beacon sessions.

Root key advances per epoch with HKDF-SHA256; each direction gets a
message-key chain where a message key is used once. Skipped keys are
bounded (FIFO, 64 entries), unknown/old epochs fail closed and receive
state is committed only after AEAD authentication succeeds.

Forward secrecy is symmetric-chain forward secrecy: advancing an epoch
erases old chain keys, but there is no DH ratchet in this version and thus
no post-compromise healing. See ``docs``/README for that limitation.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_SEND_INFO = b"lazyown-ratchet-send"
_RECV_INFO = b"lazyown-ratchet-recv"
_ROOT_INFO = b"lazyown-ratchet-root"
_RATCHET_DOMAIN = b"lazyown-ratchet-v1\x00"
_MAX_SKIPPED = 64
_MAX_RATCHET_PLAINTEXT = 16 * 1024 * 1024
RATCHET_ADVANCE_MESSAGES = 256
MAX_RATCHET_COUNTER = (1 << 63) - 1
MAX_RATCHET_EPOCH = (1 << 63) - 1
DIRECTION_BEACON_TO_C2 = 0
DIRECTION_C2_TO_BEACON = 1


class RatchetError(ValueError):
    """Raised for stale, replayed or malformed ratchet messages."""


def _wipe(data: bytearray | None) -> None:
    """Best-effort in-place zeroization of a mutable key buffer."""
    if isinstance(data, bytearray):
        for index in range(len(data)):
            data[index] = 0


def _hkdf(secret: bytes, info: bytes, length: int = 32) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=b"lazyown-ratchet-v1", info=info).derive(secret)


def _message_key(chain_key: bytes, counter: int) -> bytes:
    return _hkdf(chain_key, counter.to_bytes(8, "big"), 32)


def _next_chain(chain_key: bytes) -> bytes:
    return _hkdf(chain_key, b"-next", 32)


def _nonce(counter: int) -> bytes:
    if not 0 <= counter <= MAX_RATCHET_COUNTER:
        raise RatchetError("ratchet counter out of range")
    return counter.to_bytes(12, "big")


def _ratchet_aad(direction: int, epoch: int, counter: int, aad: bytes) -> bytes:
    return (
        _RATCHET_DOMAIN
        + bytes((direction & 0xFF,))
        + epoch.to_bytes(8, "big")
        + counter.to_bytes(8, "big")
        + bytes(aad)
    )


def _direction_for(role: str, sealing: bool) -> int:
    initiator = role != "responder"
    if sealing:
        return DIRECTION_BEACON_TO_C2 if initiator else DIRECTION_C2_TO_BEACON
    return DIRECTION_C2_TO_BEACON if initiator else DIRECTION_BEACON_TO_C2


@dataclass
class RatchetSession:
    """Per-direction message-key ratchet driven by a root epoch key."""

    root_key: bytes
    role: str = "initiator"
    epoch: int = 0
    send_chain: bytes = b""
    recv_chain: bytes = b""
    send_counter: int = 0
    recv_counter: int = 0
    skipped: dict[tuple[int, int], bytes] = field(default_factory=dict)
    _closed: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        """Derive directional chains for the initial epoch when absent."""
        self.root_key = bytearray(self.root_key)
        if len(self.root_key) != 32:
            raise RatchetError("ratchet root key must be 32 bytes")
        if self.role not in ("initiator", "responder"):
            raise RatchetError("ratchet role must be initiator or responder")
        if not self.send_chain:
            send_info, recv_info = (_SEND_INFO, _RECV_INFO) if self.role != "responder" else (_RECV_INFO, _SEND_INFO)
            self.send_chain = bytearray(_hkdf(bytes(self.root_key), send_info + self.epoch.to_bytes(8, "big")))
            self.recv_chain = bytearray(_hkdf(bytes(self.root_key), recv_info + self.epoch.to_bytes(8, "big")))
        else:
            self.send_chain = bytearray(self.send_chain)
            self.recv_chain = bytearray(self.recv_chain or b"")
        self.skipped = {key: bytearray(value) for key, value in self.skipped.items()}

    def _ensure_open(self) -> None:
        if self._closed:
            raise RatchetError("ratchet session is closed")

    def _derive_next_epoch(self) -> tuple[bytes, bytes, bytes]:
        root = _hkdf(bytes(self.root_key), _ROOT_INFO + self.epoch.to_bytes(8, "big"))
        epoch = self.epoch + 1
        send = _hkdf(root, _SEND_INFO + epoch.to_bytes(8, "big"))
        recv = _hkdf(root, _RECV_INFO + epoch.to_bytes(8, "big"))
        if self.role == "responder":
            send, recv = recv, send
        return root, send, recv

    def ratchet(self) -> None:
        """Advance to a new epoch and discard old and skipped keys."""
        self._ensure_open()
        if self.epoch >= MAX_RATCHET_EPOCH:
            raise RatchetError("ratchet epoch exhausted")
        root, send, recv = self._derive_next_epoch()
        _wipe(self.root_key)
        _wipe(self.send_chain)
        _wipe(self.recv_chain)
        for value in self.skipped.values():
            _wipe(value)
        self.root_key = bytearray(root)
        self.send_chain = bytearray(send)
        self.recv_chain = bytearray(recv)
        self.epoch += 1
        self.send_counter = 0
        self.recv_counter = 0
        self.skipped.clear()

    def close(self) -> None:
        """Erase all ratchet key material and mark the session unusable."""
        if self._closed:
            return
        _wipe(self.root_key)
        _wipe(self.send_chain)
        _wipe(self.recv_chain)
        for value in self.skipped.values():
            _wipe(value)
        self.skipped.clear()
        self.send_counter = 0
        self.recv_counter = 0
        self._closed = True

    def send_coordinates(self) -> tuple[int, int]:
        """Return the next ``(epoch, counter)`` without mutating state."""
        self._ensure_open()
        return self.epoch, self.send_counter

    def _send_key(self) -> tuple[int, bytes]:
        self._ensure_open()
        counter = self.send_counter
        if counter > MAX_RATCHET_COUNTER:
            raise RatchetError("ratchet counter exhausted")
        key = _message_key(bytes(self.send_chain), counter)
        next_chain = _next_chain(bytes(self.send_chain))
        _wipe(self.send_chain)
        self.send_chain = bytearray(next_chain)
        self.send_counter += 1
        return counter, key

    def _advance_copy(self) -> tuple[bytes, bytes, bytes, int]:
        """Compute the next epoch's root and chains without mutating self."""
        root = _hkdf(bytes(self.root_key), _ROOT_INFO + self.epoch.to_bytes(8, "big"))
        next_epoch = self.epoch + 1
        send = _hkdf(root, _SEND_INFO + next_epoch.to_bytes(8, "big"))
        recv = _hkdf(root, _RECV_INFO + next_epoch.to_bytes(8, "big"))
        if self.role == "responder":
            send, recv = recv, send
        return root, send, recv, next_epoch

    def _plan_recv(self, epoch: int, counter: int):
        self._ensure_open()
        if not 0 <= counter <= MAX_RATCHET_COUNTER:
            raise RatchetError("ratchet counter out of range")
        if not 0 <= epoch <= MAX_RATCHET_EPOCH:
            raise RatchetError("ratchet epoch out of range")
        if epoch not in (self.epoch, self.epoch + 1):
            raise RatchetError("stale or unknown ratchet epoch")
        if epoch == self.epoch + 1:
            if self.epoch >= MAX_RATCHET_EPOCH:
                raise RatchetError("ratchet epoch exhausted")
            root, send, recv, new_epoch = self._advance_copy()
            root_b, send_b, recv_b = bytearray(root), bytearray(send), bytearray(recv)
            chain = bytearray(recv)
            recv_counter = 0
            skipped: dict[tuple[int, int], bytearray] = {}
            epoch_for_use = new_epoch
        else:
            root_b = bytearray(self.root_key)
            send_b = bytearray(self.send_chain)
            recv_b = bytearray(self.recv_chain)
            chain = bytearray(self.recv_chain)
            recv_counter = self.recv_counter
            skipped = {key: bytearray(value) for key, value in self.skipped.items()}
            epoch_for_use = self.epoch
        cache_key = (epoch, counter)
        if cache_key in skipped:
            key = bytes(skipped.pop(cache_key))
            return key, root_b, send_b, chain, recv_counter, skipped, epoch_for_use
        if counter < recv_counter:
            raise RatchetError("replayed ratchet counter")
        if counter - recv_counter > _MAX_SKIPPED:
            raise RatchetError("counter beyond skipped-key window")
        while recv_counter < counter:
            skipped_key = _message_key(bytes(chain), recv_counter)
            skipped[(epoch_for_use, recv_counter)] = bytearray(skipped_key)
            while len(skipped) > _MAX_SKIPPED:
                oldest = next(iter(skipped))
                _wipe(skipped.pop(oldest))
            next_chain = _next_chain(bytes(chain))
            _wipe(chain)
            chain = bytearray(next_chain)
            recv_counter += 1
        key = _message_key(bytes(chain), recv_counter)
        next_chain = _next_chain(bytes(chain))
        _wipe(chain)
        chain = bytearray(next_chain)
        recv_counter += 1
        return key, root_b, send_b, chain, recv_counter, skipped, epoch_for_use

    def seal(self, plaintext: bytes, aad: bytes = b"") -> tuple[int, int, bytes]:
        """Encrypt with the next one-time send key; returns (epoch, counter, nonce||ct||tag)."""
        self._ensure_open()
        body = bytes(plaintext)
        if len(body) > _MAX_RATCHET_PLAINTEXT:
            raise RatchetError("ratchet plaintext too large")
        epoch = self.epoch
        if epoch > MAX_RATCHET_EPOCH:
            raise RatchetError("ratchet epoch out of range")
        counter, key = self._send_key()
        try:
            nonce = _nonce(counter)
            direction = _direction_for(self.role, True)
            full_aad = _ratchet_aad(direction, epoch, counter, aad)
            ciphertext = AESGCM(key).encrypt(nonce, body, full_aad)
        finally:
            # wipe the transient message key copy
            buf = bytearray(key)
            _wipe(buf)
        if self.send_counter >= RATCHET_ADVANCE_MESSAGES and self.epoch < MAX_RATCHET_EPOCH:
            self.ratchet()
        return epoch, counter, nonce + ciphertext

    def open(self, epoch: int, counter: int, blob: bytes, aad: bytes = b"") -> bytes:
        """Decrypt a message with its one-time receive key, transactionally."""
        self._ensure_open()
        raw = bytes(blob)
        if len(raw) < 12 + 16:
            raise RatchetError("truncated ratchet message")
        if len(raw) > 12 + 16 + _MAX_RATCHET_PLAINTEXT:
            raise RatchetError("ratchet message too large")
        nonce = _nonce(counter)
        if raw[:12] != nonce:
            raise RatchetError("ratchet nonce does not match counter")
        key, new_root, new_send, new_chain, new_counter, new_skipped, new_epoch = self._plan_recv(epoch, counter)
        direction = _direction_for(self.role, False)
        full_aad = _ratchet_aad(direction, epoch, counter, aad)
        try:
            plaintext = AESGCM(key).decrypt(nonce, raw[12:], full_aad)
        except InvalidTag as exc:
            raise RatchetError("ratchet authentication failed") from exc
        # Commit the prepared transition only after successful authentication.
        _wipe(self.root_key)
        _wipe(self.send_chain)
        _wipe(self.recv_chain)
        for value in self.skipped.values():
            _wipe(value)
        self.root_key = new_root
        self.send_chain = new_send
        self.recv_chain = new_chain
        self.recv_counter = new_counter
        self.skipped = new_skipped
        if new_epoch != self.epoch:
            self.epoch = new_epoch
            self.send_counter = 0
        return plaintext


def key_id(public_key: bytes) -> str:
    """Return a stable fingerprint for a public key."""
    return hashlib.sha256(public_key).hexdigest()[:16]


__all__ = [
    "DIRECTION_BEACON_TO_C2",
    "DIRECTION_C2_TO_BEACON",
    "MAX_RATCHET_COUNTER",
    "MAX_RATCHET_EPOCH",
    "RATCHET_ADVANCE_MESSAGES",
    "RatchetError",
    "RatchetSession",
    "key_id",
]
