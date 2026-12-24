"""Forward-secure symmetric rekey/ratchet for long-dwell beacon sessions.

Root key advances per epoch with HKDF-SHA256; each direction gets a
message-key chain where a message key is used once. Skipped keys are
bounded and unknown/old epochs fail closed.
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
_MAX_SKIPPED = 64


class RatchetError(ValueError):
    """Raised for stale, replayed or malformed ratchet messages."""


def _hkdf(secret: bytes, info: bytes, length: int = 32) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=b"lazyown-ratchet-v1", info=info).derive(secret)


def _message_key(chain_key: bytes, counter: int) -> bytes:
    return _hkdf(chain_key, counter.to_bytes(8, "big"), 32)


def _next_chain(chain_key: bytes) -> bytes:
    return _hkdf(chain_key, b"-next", 32)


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

    def __post_init__(self) -> None:
        """Derive directional chains for the initial epoch when absent."""
        if not self.send_chain:
            send_info, recv_info = (_SEND_INFO, _RECV_INFO) if self.role != "responder" else (_RECV_INFO, _SEND_INFO)
            self.send_chain = _hkdf(self.root_key, send_info + self.epoch.to_bytes(8, "big"))
            self.recv_chain = _hkdf(self.root_key, recv_info + self.epoch.to_bytes(8, "big"))

    def _derive_next_epoch(self) -> tuple[bytes, bytes, bytes]:
        root = _hkdf(self.root_key, _ROOT_INFO + self.epoch.to_bytes(8, "big"))
        epoch = self.epoch + 1
        send = _hkdf(root, _SEND_INFO + epoch.to_bytes(8, "big"))
        recv = _hkdf(root, _RECV_INFO + epoch.to_bytes(8, "big"))
        if self.role == "responder":
            send, recv = recv, send
        return root, send, recv

    def ratchet(self) -> None:
        """Advance to a new epoch and discard old and skipped keys."""
        root, send, recv = self._derive_next_epoch()
        self.root_key, self.send_chain, self.recv_chain = root, send, recv
        self.epoch += 1
        self.send_counter = 0
        self.recv_counter = 0
        self.skipped.clear()

    def _send_key(self) -> tuple[int, bytes]:
        key = _message_key(self.send_chain, self.send_counter)
        counter = self.send_counter
        self.send_chain = _next_chain(self.send_chain)
        self.send_counter += 1
        return counter, key

    def _recv_key(self, epoch: int, counter: int) -> bytes:
        if epoch != self.epoch:
            raise RatchetError("stale or unknown ratchet epoch")
        cached = self.skipped.pop((epoch, counter), None)
        if cached is not None:
            return cached
        if counter < self.recv_counter:
            raise RatchetError("replayed ratchet counter")
        if counter - self.recv_counter > _MAX_SKIPPED:
            raise RatchetError("counter beyond skipped-key window")
        while self.recv_counter < counter:
            self.skipped[(epoch, self.recv_counter)] = _message_key(self.recv_chain, self.recv_counter)
            self.recv_chain = _next_chain(self.recv_chain)
            self.recv_counter += 1
        key = _message_key(self.recv_chain, self.recv_counter)
        self.recv_chain = _next_chain(self.recv_chain)
        self.recv_counter += 1
        if len(self.skipped) > _MAX_SKIPPED:
            self.skipped = dict(list(self.skipped.items())[-_MAX_SKIPPED:])
        return key

    def seal(self, plaintext: bytes, aad: bytes = b"") -> tuple[int, int, bytes]:
        """Encrypt with the next one-time send key; returns (epoch, counter, nonce||ct)."""
        counter, key = self._send_key()
        nonce = counter.to_bytes(12, "big")
        return self.epoch, counter, nonce + AESGCM(key).encrypt(nonce, plaintext, aad + self.epoch.to_bytes(8, "big"))

    def open(self, epoch: int, counter: int, blob: bytes, aad: bytes = b"") -> bytes:
        """Decrypt a message with its one-time receive key."""
        if len(blob) < 12 + 16:
            raise RatchetError("truncated ratchet message")
        key = self._recv_key(epoch, counter)
        nonce, ciphertext = blob[:12], blob[12:]
        try:
            return AESGCM(key).decrypt(nonce, ciphertext, aad + epoch.to_bytes(8, "big"))
        except InvalidTag as exc:
            raise RatchetError("ratchet authentication failed") from exc


def key_id(public_key: bytes) -> str:
    """Return a stable fingerprint for a public key."""
    return hashlib.sha256(public_key).hexdigest()[:16]


__all__ = ["RatchetSession", "RatchetError", "key_id"]
