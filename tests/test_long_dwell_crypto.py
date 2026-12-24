"""Long-dwell ratchet forward secrecy and signed tasking ledger."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from modules.key_ratchet import RatchetError, RatchetSession
from modules.tasking_ledger import TaskingLedger


def test_ratchet_seals_opens_and_rejects_replay():
    sender = RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = RatchetSession(root_key=b"k" * 32, role="responder")
    epoch, counter, blob = sender.seal(b"tasking")
    assert receiver.open(epoch, counter, blob) == b"tasking"
    with pytest.raises(RatchetError):
        receiver.open(epoch, counter, blob)


def test_ratchet_new_epoch_rejects_old_messages():
    sender = RatchetSession(root_key=b"k" * 32, role="initiator")
    receiver = RatchetSession(root_key=b"k" * 32, role="responder")
    old_epoch, old_counter, old_blob = sender.seal(b"old")
    sender.ratchet()
    epoch, counter, blob = sender.seal(b"new")
    with pytest.raises(RatchetError):
        receiver.open(epoch, counter, blob)  # receiver has not advanced
    receiver.ratchet()
    assert receiver.open(epoch, counter, blob) == b"new"
    with pytest.raises(RatchetError):
        receiver.open(old_epoch, old_counter, old_blob)


def test_signed_tasking_ledger_and_tamper(tmp_path):
    ledger = TaskingLedger(tmp_path / "tasking.jsonl")
    key = Ed25519PrivateKey.generate()
    ledger.append(key, "lazynmap 10.0.0.5", target="10.0.0.5", task_id="t1")
    ledger.append(key, "auto_pwn 10.0.0.5", target="10.0.0.5", task_id="t1")
    assert ledger.verify(key.public_key()) is True
    path = ledger.path
    text = path.read_text(encoding="utf-8").replace("auto_pwn", "evil_cmd", 1)
    path.write_text(text, encoding="utf-8")
    assert ledger.verify(key.public_key()) is False


def test_beacon_protocol_session_derives_ratchet_pair():
    from modules.beacon_protocol import ratchet_for_session, respond_handshake, start_handshake

    initiator = start_handshake()
    reply, server_keys = respond_handshake(initiator.hello())
    client_keys = initiator.finish(reply)
    client_ratchet = ratchet_for_session(client_keys, role="initiator")
    server_ratchet = ratchet_for_session(server_keys, role="responder")
    epoch, counter, blob = client_ratchet.seal(b"beacon tasking")
    assert server_ratchet.open(epoch, counter, blob) == b"beacon tasking"
